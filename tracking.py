import asyncio
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone

from albion import AlbionClient, AlbionError, AlbionNotFound, combat_ids, combat_time, compact_combat, parse_time
from config import Settings
from storage import Store


logger = logging.getLogger(__name__)
BATTLE_HISTORY = timedelta(days=30)
BATTLE_OVERLAP = timedelta(days=2)
COMBAT_OVERLAP = timedelta(minutes=5)
COMBAT_RECOVERY_WINDOW = timedelta(days=2)
GAMEINFO_HISTORY_SIZE = 10
ARCHIVE_PAGE_SIZE = 20


class Tracking:
    def __init__(self, settings: Settings, client: AlbionClient, store: Store):
        self.settings = settings
        self.client = client
        self.store = store
        self.last_battle_scan: datetime | None = None

    async def player_combat(self, player_id: str) -> tuple[list[list[dict]], bool]:
        results = await asyncio.gather(
            self.client.player_combat(player_id, "kills"),
            self.client.player_combat(player_id, "deaths"),
            return_exceptions=True,
        )
        lists = []
        failed = False
        for role, result in zip(("kills", "deaths"), results, strict=True):
            if isinstance(result, AlbionError):
                logger.warning("Gameinfo %s de %s: %s", role, self.settings.players[player_id], result)
                failed = True
            elif isinstance(result, BaseException):
                raise result
            else:
                lists.append(result)
        return lists, failed

    def save_combat(self, event: dict) -> None:
        event_id = int(event["EventId"])
        existing = self.store.get("combat", event_id)
        if not existing or "Participants" not in existing:
            self.store.record("combat", event_id, combat_time(event), compact_combat(event))

    async def recover_combat(
        self, player_id: str, since: datetime, must_reach: datetime | None
    ) -> bool:
        name = self.settings.players[player_id]
        newest = None
        previous_ids: set[int] = set()
        for page in range(1, 31):
            rows = await self.client.archive_combat_page(name, page)
            if not rows:
                break
            ids = {int(row["EventId"]) for row in rows}
            if ids == previous_ids:
                raise AlbionError(f"AlbionBB repitió una página de {name}.")
            previous_ids = ids
            dated = [(combat_time(row), int(row["EventId"])) for row in rows]
            if newest is None:
                newest = max(occurred_at for occurred_at, _ in dated)
            for occurred_at, event_id in dated:
                if occurred_at < since or self.store.get("combat", event_id):
                    continue
                event = await self.client.archive_combat_detail(event_id)
                if player_id in combat_ids(event):
                    self.save_combat(event)
            if len(rows) < ARCHIVE_PAGE_SIZE or min(date for date, _ in dated) <= since:
                break
        else:
            logger.warning("AlbionBB alcanzó 30 páginas de recuperación para %s.", name)
        return must_reach is None or (newest is not None and newest >= must_reach)

    async def collect_player_combat(self, player_id: str, now: datetime) -> None:
        previous = self.store.last_combat_scan(player_id)
        since = datetime.fromtimestamp(previous, timezone.utc) if previous is not None else now
        lists, failed = await self.player_combat(player_id)
        for rows in lists:
            for event in rows:
                if player_id in combat_ids(event):
                    self.save_combat(event)

        # Cada lista de Gameinfo devuelve hasta 10 eventos y no avanza con offset.
        full_since_last_scan = [
            min(combat_time(event) for event in rows)
            for rows in lists
            if previous is not None and len(rows) >= GAMEINFO_HISTORY_SIZE
        ]
        must_reach = max((date for date in full_since_last_scan if date > since), default=None)
        if failed or must_reach is not None:
            floor = max(since - COMBAT_OVERLAP, now - COMBAT_RECOVERY_WINDOW)
            recovered = await self.recover_combat(player_id, floor, must_reach)
            if not recovered:
                logger.info("AlbionBB aún está indexando los combates de %s.", self.settings.players[player_id])
                return
        if not failed or previous is None:
            self.store.mark_combat_scan(player_id, now)

    async def collect_combat(self) -> None:
        now = datetime.now(timezone.utc)
        results = await asyncio.gather(
            *(self.collect_player_combat(player_id, now) for player_id in self.settings.players),
            return_exceptions=True,
        )
        for player_id, result in zip(self.settings.players, results, strict=True):
            if isinstance(result, (AlbionError, ValueError, KeyError, TypeError)):
                logger.warning("Seguimiento de %s: %s", self.settings.players[player_id], result)
            elif isinstance(result, BaseException):
                raise result

    async def latest_combat(self, player_id: str) -> dict | None:
        events = await self.player_combat_history(player_id, limit=1)
        return events[0] if events else None

    async def player_combat_history(self, player_id: str, *, limit: int = 15) -> list[dict]:
        lists, failed = await self.player_combat(player_id)
        by_id: dict[int, dict] = {}
        for rows in lists:
            for event in rows:
                if player_id in combat_ids(event):
                    compacted = compact_combat(event)
                    by_id[compacted["EventId"]] = compacted
                    self.store.record("combat", compacted["EventId"], combat_time(compacted), compacted)
        if failed and not by_id:
            try:
                rows = await self.client.archive_combat_page(self.settings.players[player_id], 1)
                for row in rows[: min(5, limit)]:
                    event = await self.client.archive_combat_detail(int(row["EventId"]))
                    if player_id in combat_ids(event):
                        compacted = compact_combat(event)
                        by_id[compacted["EventId"]] = compacted
                        self.store.record("combat", compacted["EventId"], combat_time(compacted), compacted)
            except AlbionError:
                if not by_id:
                    stored = self.store.player_recent_combats(player_id, limit=limit)
                    if stored:
                        return stored
                    raise
        for stored in self.store.player_recent_combats(player_id, limit=limit * 2):
            by_id.setdefault(int(stored["EventId"]), stored)
        ordered = sorted(by_id.values(), key=combat_time, reverse=True)
        return ordered[:limit]

    async def get_combat_event(self, event_id: int) -> dict | None:
        saved = self.store.get("combat", event_id)
        if saved and "Participants" in saved:
            return saved
        if hasattr(self.client, "combat_event"):
            try:
                raw = await self.client.combat_event(event_id)
                compacted = compact_combat(raw)
                self.store.record("combat", event_id, combat_time(compacted), compacted)
                return compacted
            except AlbionError:
                return saved
        return saved

    async def enrich_combat(self, event: dict, *, enable_silver: bool = True) -> dict:
        if not enable_silver or event.get("Valuation") or not hasattr(self.client, "valuate_combat"):
            return event
        try:
            valuation = await self.client.valuate_combat(event)
            enriched = dict(event)
            enriched["Valuation"] = valuation
            return enriched
        except Exception as exc:
            logger.debug("No se pudo valorizar combate #%s (%s)", event.get("EventId"), exc)
            return event

    async def get_battle_report(self, battle_id: int) -> dict:
        report = self.store.get("battle", battle_id)
        if report is not None and "guilds" in report:
            return report
        try:
            fetched = await self.client.archived_battle(battle_id, self.settings.players)
            self.store.record("battle", battle_id, parse_time(fetched["end"]), fetched)
            return fetched
        except AlbionError as archive_error:
            if report is not None:
                return report
            try:
                fetched = await self.client.gameinfo_battle(battle_id, self.settings.players)
                return fetched
            except AlbionNotFound:
                if not isinstance(archive_error, AlbionNotFound):
                    raise archive_error
                raise

    def compute_streak(self, player_id: str, current_event: dict | None = None) -> dict:
        history = self.store.player_recent_combats(player_id, limit=40)
        if current_event is not None:
            eid = int(current_event["EventId"])
            if not any(int(item["EventId"]) == eid for item in history):
                history.insert(0, current_event)
            history.sort(key=combat_time, reverse=True)

        kill_streak = 0
        death_streak = 0
        for ev in history:
            is_killer = (ev.get("Killer") or {}).get("Id") == player_id
            is_victim = (ev.get("Victim") or {}).get("Id") == player_id
            if is_victim and not is_killer:
                if kill_streak > 0:
                    break
                death_streak += 1
            elif is_killer:
                if death_streak > 0:
                    break
                kill_streak += 1

        kills = sum(1 for ev in history if (ev.get("Killer") or {}).get("Id") == player_id)
        deaths = sum(1 for ev in history if (ev.get("Victim") or {}).get("Id") == player_id)
        nemesis = Counter(
            (ev.get("Killer") or {}).get("Name")
            for ev in history
            if (ev.get("Victim") or {}).get("Id") == player_id and (ev.get("Killer") or {}).get("Name")
        )
        return {
            "kill_streak": kill_streak,
            "death_streak": death_streak,
            "recent_kills": kills,
            "recent_deaths": deaths,
            "nemesis": nemesis.most_common(1)[0] if nemesis else None,
        }

    def squad_battle_summary(self, days: int = 30) -> list[dict]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        reports = self.recent_battles(since)
        summary = []
        for player_id, name in self.settings.players.items():
            rows = [r["participants"][player_id] for r in reports if player_id in r["participants"]]
            kills = sum(row["kills"] for row in rows)
            deaths = sum(row["deaths"] for row in rows)
            assists = sum(row.get("assists", 0) for row in rows)
            damage = sum(row.get("damage", 0) for row in rows)
            healing = sum(row.get("healing", 0) for row in rows)
            fame = sum(row.get("fame", 0) for row in rows)
            ips = [row["ip"] for row in rows if row.get("ip")]
            roles = Counter(row["role"] for row in rows if row.get("role"))
            weapons = Counter(row["weapon"] for row in rows if row.get("weapon"))
            tourist_battles = sum(
                1
                for row in rows
                if row["kills"] == 0
                and row["deaths"] == 0
                and row.get("damage", 0) == 0
                and row.get("healing", 0) == 0
            )
            guild = next((row["guild"] for row in rows if row.get("guild")), None)
            summary.append(
                {
                    "id": player_id,
                    "name": name,
                    "guild": guild,
                    "battles": len(rows),
                    "kills": kills,
                    "deaths": deaths,
                    "assists": assists,
                    "damage": damage,
                    "healing": healing,
                    "fame": fame,
                    "avg_ip": round(sum(ips) / len(ips)) if ips else 0,
                    "top_role": roles.most_common(1)[0][0] if roles else None,
                    "top_weapon": weapons.most_common(1)[0][0] if weapons else None,
                    "tourist_battles": tourist_battles,
                }
            )
        summary.sort(key=lambda row: (row["battles"], row["kills"] + row["assists"], row["damage"] + row["healing"]), reverse=True)
        return summary

    async def collect_battles(self) -> None:
        now = datetime.now(timezone.utc)
        since = now - BATTLE_HISTORY
        if self.last_battle_scan is not None:
            since = max(since, self.last_battle_scan - BATTLE_OVERLAP)

        results = await asyncio.gather(
            *(self.client.player_battles(player_id, since) for player_id in self.settings.players),
            return_exceptions=True,
        )
        complete_scan = True
        candidates: dict[int, set[str]] = {}
        for player_id, rows in zip(self.settings.players, results, strict=True):
            if isinstance(rows, AlbionError):
                logger.warning("Batallas de %s: %s", self.settings.players[player_id], rows)
                complete_scan = False
                continue
            if isinstance(rows, BaseException):
                raise rows
            for row in rows:
                if (
                    row.get("completeness") == "complete"
                    and int(row.get("battleTotalPlayers") or 0) >= self.settings.battle_min_players
                    and parse_time(row["occurredAt"]) >= since
                ):
                    candidates.setdefault(int(row["battleId"]), set()).add(player_id)

        pending = []
        for battle_id, expected_players in candidates.items():
            saved = self.store.get("battle", battle_id)
            if saved is None or not expected_players.issubset(saved["participants"]):
                pending.append(battle_id)

        for start in range(0, len(pending), 6):
            batch = pending[start : start + 6]
            reports = await asyncio.gather(
                *(self.client.archived_battle(battle_id, self.settings.players) for battle_id in batch),
                return_exceptions=True,
            )
            for battle_id, report in zip(batch, reports, strict=True):
                if isinstance(report, (AlbionError, ValueError, KeyError, TypeError)):
                    logger.warning("Reporte de batalla %s: %s", battle_id, report)
                    complete_scan = False
                    continue
                if isinstance(report, BaseException):
                    raise report
                if (
                    report["status"] == "complete"
                    and report["total_players"] >= self.settings.battle_min_players
                    and report["participants"]
                ):
                    self.store.record("battle", battle_id, parse_time(report["end"]), report)
        if complete_scan:
            if self.last_battle_scan is None:
                logger.info("Historial de batallas cargado (%s reportes encontrados).", len(candidates))
            self.last_battle_scan = now

    def recent_battles(self, since: datetime) -> list[dict]:
        results = self.store.recent_battles(since)
        for report in results:
            report["participants"] = {
                player_id: stats
                for player_id, stats in report["participants"].items()
                if player_id in self.settings.players
            }
        return [
            report
            for report in results
            if report["participants"] and report["total_players"] >= self.settings.battle_min_players
        ]

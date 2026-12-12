import asyncio
import logging
from datetime import datetime, timedelta, timezone

from albion import AlbionClient, AlbionError, combat_ids, combat_time, compact_combat, parse_time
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
        if not self.store.get("combat", event_id):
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
        lists, failed = await self.player_combat(player_id)
        events = [event for rows in lists for event in rows if player_id in combat_ids(event)]
        if failed:
            try:
                rows = await self.client.archive_combat_page(self.settings.players[player_id], 1)
                for row in rows[:3]:
                    if events and combat_time(row) <= max(map(combat_time, events)):
                        break
                    event = await self.client.archive_combat_detail(int(row["EventId"]))
                    if player_id in combat_ids(event):
                        events.append(event)
                        break
            except AlbionError:
                if not events:
                    raise
        return compact_combat(max(events, key=combat_time)) if events else None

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

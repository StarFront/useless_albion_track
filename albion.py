import asyncio
import logging
import re
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from statistics import median
from time import monotonic
from urllib.parse import quote, urlsplit

import aiohttp


GAMEINFO = "https://gameinfo.albiononline.com/api/gameinfo"
BATTLES_API = "https://albionbattles.com/api/v1/west"
BATTLES_WEB = "https://albionbattles.com/west/battles"
ALBIONBB_API = "https://api.albionbb.com/us"
ALBIONBB_WEB = "https://albionbb.com/battles"
KILLBOARD_WEB = "https://albiononline.com/killboard/kill"
PLAYER_WEB = "https://albiononline.com/killboard/player"
RENDER = "https://render.albiononline.com/v1/item"
AODP_API = "https://west.albion-online-data.com/api/v2/stats"
PRICE_LOCATIONS = "Caerleon,Bridgewatch,Fort Sterling,Lymhurst,Martlock,Thetford,Brecilien"
PRICE_TTL_SECONDS = 1800
PROFILE_TTL_SECONDS = 300
HOST_CONCURRENCY = {
    "gameinfo.albiononline.com": 5,
    "render.albiononline.com": 8,
    "albionbattles.com": 6,
    "api.albionbb.com": 5,
    "west.albion-online-data.com": 4,
}
logger = logging.getLogger(__name__)


class AlbionError(Exception):
    pass


class AlbionNotFound(AlbionError):
    pass


def parse_time(value: str) -> datetime:
    # Gameinfo usa Z y hasta nanosegundos. Albion Battles usa offsets como +00.
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    elif re.search(r"[+-][0-9]{2}$", value[10:]):
        value += ":00"
    value = re.sub(r"\.([0-9]+)", lambda part: "." + part[1][:6].ljust(6, "0"), value, count=1)
    date = datetime.fromisoformat(value)
    if date.utcoffset() is None:
        raise ValueError("La marca de tiempo de Albion no incluye zona horaria.")
    return date


def combat_time(event: dict) -> datetime:
    return parse_time(event["TimeStamp"])


def combat_ids(event: dict) -> set[str]:
    return {
        (event.get("Killer") or {}).get("Id", ""),
        (event.get("Victim") or {}).get("Id", ""),
    }


def _compact_equipment(raw: dict | None) -> dict:
    result = {}
    for slot, item in (raw or {}).items():
        if item and item.get("Type"):
            entry = {
                "Type": item["Type"],
                "Quality": int(item.get("Quality") or 1),
            }
            count = int(item.get("Count") or 1)
            if count > 1:
                entry["Count"] = count
            result[slot] = entry
    return result


def _compact_inventory(raw: list | None) -> list[dict]:
    items = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("Type"):
            continue
        items.append(
            {
                "Type": item["Type"],
                "Quality": int(item.get("Quality") or 1),
                "Count": max(1, int(item.get("Count") or 1)),
            }
        )
    return items


def compact_combat(event: dict) -> dict:
    raw_participants = [p for p in (event.get("Participants") or []) if isinstance(p, dict)]
    participants = []
    for actor in raw_participants:
        main_hand = ((actor.get("Equipment") or {}).get("MainHand") or {}).get("Type")
        participants.append(
            {
                "Id": actor.get("Id"),
                "Name": actor.get("Name") or "Desconocido",
                "GuildName": actor.get("GuildName") or None,
                "AllianceName": actor.get("AllianceName") or actor.get("AllianceTag") or None,
                "AverageItemPower": round(actor.get("AverageItemPower") or 0),
                "DamageDone": round(float(actor.get("DamageDone") or 0)),
                "SupportHealingDone": round(float(actor.get("SupportHealingDone") or 0)),
                "Weapon": main_hand,
            }
        )
    participants.sort(key=lambda row: (row["DamageDone"] + row["SupportHealingDone"], row["AverageItemPower"]), reverse=True)

    raw_group = [g for g in (event.get("GroupMembers") or []) if isinstance(g, dict)]
    group_members = [
        {
            "Id": member.get("Id"),
            "Name": member.get("Name") or "Desconocido",
            "GuildName": member.get("GuildName") or None,
        }
        for member in raw_group[:20]
    ]

    num_participants = int(event.get("numberOfParticipants") or len(participants) or 1)
    group_count = int(event.get("groupMemberCount") or len(group_members) or 1)

    result = {
        "EventId": int(event["EventId"]),
        "TimeStamp": event["TimeStamp"],
        "TotalVictimKillFame": int(event.get("TotalVictimKillFame") or 0),
        "BattleId": int(event["BattleId"]) if event.get("BattleId") else None,
        "KillArea": event.get("KillArea") or "OPEN_WORLD",
        "Type": event.get("Type") or "KILL",
        "NumberOfParticipants": max(1, num_participants),
        "GroupMemberCount": max(1, group_count),
        "Participants": participants[:16],
        "GroupMembers": group_members,
    }
    for side in ("Killer", "Victim"):
        fighter = event.get(side) or {}
        compact_side = {
            "Id": fighter.get("Id"),
            "Name": fighter.get("Name") or "Desconocido",
            "GuildName": fighter.get("GuildName") or None,
            "AllianceName": fighter.get("AllianceName") or fighter.get("AllianceTag") or None,
            "AverageItemPower": round(fighter.get("AverageItemPower") or 0),
            "KillFame": int(fighter.get("KillFame") or 0),
            "DeathFame": int(fighter.get("DeathFame") or 0),
            "FameRatio": fighter.get("FameRatio"),
            "Equipment": _compact_equipment(fighter.get("Equipment")),
        }
        if side == "Victim":
            compact_side["Inventory"] = _compact_inventory(fighter.get("Inventory"))
        result[side] = compact_side
    return result


def _compact_leader(raw: dict | None, metric_key: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = raw.get("name") or raw.get("playerName")
    if not name:
        return None
    value = raw.get(metric_key)
    if value is None and metric_key == "most_expensive_death":
        value = raw.get("fame")
    return {
        "id": raw.get("id") or raw.get("playerId"),
        "name": name,
        "guild": raw.get("guildName") or None,
        "value": int(value or 0),
        "event_id": int(raw["eventId"]) if raw.get("eventId") else None,
        "weapon": ((raw.get("equipment") or {}).get("MainHand") or {}).get("Type"),
    }


def battle_report(data: dict, players: dict[str, str], *, indexed: bool) -> dict:
    roster = data.get("participants") if indexed else (data.get("players") or {}).values()
    roster = list(roster or [])

    participants = {}
    for player in roster:
        pid = player.get("id")
        if pid not in players:
            continue
        equip = _compact_equipment(player.get("equipment"))
        entry = {
            "name": player.get("name") or players[pid],
            "guild": player.get("guildName") or None,
            "alliance": player.get("allianceName") or None,
            "kills": int(player.get("kills") or 0),
            "deaths": int(player.get("deaths") or 0),
            "fame": int(player.get("killFame") or 0),
        }
        for field in ("damage", "healing", "assists"):
            if player.get(field) is not None:
                entry[field] = int(player[field])
        if player.get("averageItemPower") is not None:
            entry["ip"] = round(float(player["averageItemPower"]))
        if player.get("role"):
            entry["role"] = str(player["role"]).lower()
        if equip:
            entry["equipment"] = equip
            if "MainHand" in equip:
                entry["weapon"] = equip["MainHand"]["Type"]
        participants[pid] = entry

    raw_guilds = data.get("guilds")
    guilds_iter = raw_guilds.values() if isinstance(raw_guilds, dict) else (raw_guilds or [])
    guilds = []
    for guild in guilds_iter:
        if not isinstance(guild, dict) or not guild.get("name"):
            continue
        guilds.append(
            {
                "name": guild["name"],
                "alliance": guild.get("allianceName") or None,
                "players": int(guild.get("totalPlayers") or 0),
                "kills": int(guild.get("kills") or 0),
                "deaths": int(guild.get("deaths") or 0),
                "fame": int(guild.get("killFame") or 0),
                "damage": int(guild.get("damage") or 0),
                "healing": int(guild.get("healing") or 0),
                "avg_ip": round(float(guild.get("averageItemPower") or 0)),
            }
        )
    guilds.sort(key=lambda g: (g["players"], g["kills"], g["fame"]), reverse=True)

    raw_alliances = data.get("alliances")
    alliances_iter = raw_alliances.values() if isinstance(raw_alliances, dict) else (raw_alliances or [])
    alliances = []
    for ally in alliances_iter:
        if not isinstance(ally, dict) or not ally.get("name"):
            continue
        alliances.append(
            {
                "name": ally["name"],
                "players": int(ally.get("totalPlayers") or 0),
                "kills": int(ally.get("kills") or 0),
                "deaths": int(ally.get("deaths") or 0),
                "fame": int(ally.get("killFame") or 0),
            }
        )
    alliances.sort(key=lambda a: (a["players"], a["kills"], a["fame"]), reverse=True)

    analytics = data.get("analytics") if isinstance(data.get("analytics"), dict) else {}
    raw_roles = (analytics.get("roleDistribution") or {}).get("values") or []
    roles: dict[str, int] = {}
    for row in raw_roles:
        if isinstance(row, dict) and row.get("name"):
            roles[str(row["name"]).lower()] = int(row.get("value") or 0)
    if not roles:
        for player in roster:
            role = player.get("role")
            if role:
                key = str(role).lower()
                roles[key] = roles.get(key, 0) + 1

    raw_leaders = analytics.get("leaders") if isinstance(analytics.get("leaders"), dict) else {}
    leaders = {}
    for out_key, src_key, val_key in (
        ("damage", "damage", "damage"),
        ("healing", "healing", "healing"),
        ("kills", "kills", "kills"),
        ("assists", "assists", "assists"),
        ("most_expensive_death", "mostExpensiveDeath", "most_expensive_death"),
    ):
        leader = _compact_leader(raw_leaders.get(src_key), val_key)
        if leader and leader["value"] > 0:
            leaders[out_key] = leader

    raw_timeline = (analytics.get("timeline") or {}).get("series") or []
    timeline = []
    for series in raw_timeline[:6]:
        if isinstance(series, dict) and series.get("points"):
            timeline.append(
                {
                    "name": series.get("name") or "Otro",
                    "points": [[pt[0], int(pt[1])] for pt in series["points"] if isinstance(pt, list) and len(pt) >= 2],
                }
            )

    highlights = []
    for ev in data.get("events") or []:
        if not isinstance(ev, dict):
            continue
        kid = ev.get("killerId")
        vid = ev.get("victimId")
        if kid in players or vid in players:
            highlights.append(
                {
                    "id": int(ev["id"]) if ev.get("id") else 0,
                    "time": ev.get("occurredAt"),
                    "killer_id": kid,
                    "killer": ev.get("killerName") or "Desconocido",
                    "victim_id": vid,
                    "victim": ev.get("victimName") or "Desconocido",
                    "fame": int(ev.get("deathFame") or 0),
                }
            )
    highlights = highlights[:12]

    report = {
        "id": int(data["id"]),
        "start": data["startTime"],
        "end": data.get("endTime") or data["startTime"],
        "location": data.get("clusterName"),
        "total_players": len(roster) if data.get("totalPlayers") is None else int(data["totalPlayers"]),
        "total_kills": int(data.get("totalKills") or 0),
        "total_fame": int(data.get("totalFame") or 0),
        "participants": participants,
        "indexed": indexed,
        "status": data.get("completeness"),
        "guilds": guilds[:12],
        "alliances": alliances[:8],
        "roles": roles,
        "leaders": leaders,
        "timeline": timeline,
        "highlights": highlights,
    }
    if data.get("timeout"):
        report["timeout"] = data["timeout"]
    return report


def compact_profile(data: dict) -> dict:
    ls = data.get("LifetimeStatistics") or {}
    pve = ls.get("PvE") or {}
    gath = (ls.get("Gathering") or {}).get("All") or {}
    craft = ls.get("Crafting") or {}
    kill_fame = int(data.get("KillFame") or 0)
    death_fame = int(data.get("DeathFame") or 0)
    ratio = data.get("FameRatio")
    if ratio is None:
        ratio = round(kill_fame / death_fame, 2) if death_fame > 0 else float(kill_fame > 0)
    return {
        "id": data.get("Id"),
        "name": data.get("Name") or "Desconocido",
        "guild": data.get("GuildName") or None,
        "guild_id": data.get("GuildId") or None,
        "alliance": data.get("AllianceName") or data.get("AllianceTag") or None,
        "kill_fame": kill_fame,
        "death_fame": death_fame,
        "fame_ratio": round(float(ratio or 0), 2),
        "pve_total": int(pve.get("Total") or 0),
        "pve_breakdown": {
            "Avalon": int(pve.get("Avalon") or 0),
            "Outlands": int(pve.get("Outlands") or 0),
            "Mists": int(pve.get("Mists") or 0),
            "Hellgate": int(pve.get("Hellgate") or 0),
            "Corrupted": int(pve.get("CorruptedDungeon") or 0),
            "Royal": int(pve.get("Royal") or 0),
        },
        "gathering_total": int(gath.get("Total") or 0),
        "crafting_total": int(craft.get("Total") or 0),
        "fishing_fame": int(ls.get("FishingFame") or 0),
        "farming_fame": int(ls.get("FarmingFame") or 0),
        "crystal_league": int(ls.get("CrystalLeague") or 0),
    }


class AlbionClient:
    def __init__(self, session: aiohttp.ClientSession | None, *, icon_cache_dir: Path | None = None):
        self.session = session
        self.icon_cache_dir = icon_cache_dir
        if icon_cache_dir is not None:
            icon_cache_dir.mkdir(parents=True, exist_ok=True)
        self.paused_until: dict[str, float] = {}
        self.icons: OrderedDict[tuple[str, int], bytes] = OrderedDict()
        self.price_cache: dict[tuple[str, int], tuple[float, int]] = {}
        self.gold_cache: tuple[float, int] | None = None
        self.profile_cache: dict[str, tuple[float, dict]] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    def _host_semaphore(self, host: str) -> asyncio.Semaphore:
        sem = self._semaphores.get(host)
        if sem is None:
            sem = asyncio.Semaphore(HOST_CONCURRENCY.get(host, 6))
            self._semaphores[host] = sem
        return sem

    async def _get(
        self,
        url: str,
        params: dict | None = None,
        *,
        icon: bool = False,
        timeout_seconds: float | None = None,
    ):
        host = urlsplit(url).netloc
        sem = self._host_semaphore(host)
        error = None
        for attempt in range(2):
            if monotonic() < self.paused_until.get(host, 0):
                raise AlbionError(f"{host} pidió esperar por límite de solicitudes.")
            try:
                async with sem:
                    total = timeout_seconds if timeout_seconds is not None else (14 if icon else 24)
                    timeout = aiohttp.ClientTimeout(
                        total=total,
                        sock_connect=min(8.0, total),
                        sock_read=max(8.0, total - 3.0),
                    )
                    headers = {"Accept": "image/png" if icon else "application/json"}
                    async with self.session.get(url, params=params, headers=headers, timeout=timeout) as response:
                        if response.status == 404:
                            raise AlbionNotFound(f"{host} devolvió HTTP 404 para {response.url.path}.")
                        if response.status == 429:
                            try:
                                delay = max(1, float(response.headers.get("Retry-After", 60)))
                            except ValueError:
                                delay = 60
                            self.paused_until[host] = monotonic() + delay
                            raise AlbionError(f"{host} devolvió HTTP 429. Pausa de {delay:g} s.")
                        if response.status >= 500:
                            error = f"HTTP {response.status}"
                        elif response.status != 200:
                            raise AlbionError(f"{host} devolvió HTTP {response.status} para {response.url.path}.")
                        elif icon:
                            result = await response.read()
                            if result.startswith(b"\x89PNG\r\n\x1a\n"):
                                return result
                            raise AlbionError(f"{host} no devolvió un PNG.")
                        else:
                            return await response.json(content_type=None)
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError, ValueError) as exc:
                # Compatible con Python 3.10 (donde asyncio.TimeoutError no hereda de TimeoutError)
                error = str(exc) or type(exc).__name__
            if attempt == 0:
                await asyncio.sleep(1.2)
        raise AlbionError(f"{host} no respondió correctamente para {urlsplit(url).path} ({error}).")

    async def _list(self, url: str, params: dict | None = None) -> list[dict]:
        data = await self._get(url, params)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise AlbionError(f"Respuesta inesperada de {url}.")
        return data

    async def player_combat(self, player_id: str, role: str) -> list[dict]:
        return await self._list(f"{GAMEINFO}/players/{player_id}/{role}")

    async def player_profile(self, player_id: str, *, force: bool = False) -> dict:
        now = monotonic()
        cached = self.profile_cache.get(player_id)
        if not force and cached and now - cached[0] < PROFILE_TTL_SECONDS:
            return cached[1]
        try:
            data = await self._get(f"{GAMEINFO}/players/{player_id}")
        except AlbionError:
            if cached:
                return cached[1]
            raise
        if not isinstance(data, dict) or not data.get("Id"):
            raise AlbionError(f"Gameinfo devolvió un perfil inválido para {player_id}.")
        profile = compact_profile(data)
        self.profile_cache[player_id] = (now, profile)
        return profile

    async def search_player(self, query: str) -> list[dict]:
        data = await self._get(f"{GAMEINFO}/search", {"q": query.strip()})
        if not isinstance(data, dict):
            return []
        players = data.get("players") or []
        return [p for p in players if isinstance(p, dict) and p.get("Id")]

    async def combat_event(self, event_id: int) -> dict:
        try:
            data = await self._get(f"{GAMEINFO}/events/{event_id}")
            if isinstance(data, dict) and int(data.get("EventId") or 0) == event_id:
                return data
        except AlbionError:
            pass
        return await self.archive_combat_detail(event_id)

    async def archive_combat_page(self, name: str, page: int) -> list[dict]:
        return await self._list(f"{ALBIONBB_API}/kills", {"playerName": name, "page": page})

    async def archive_combat_detail(self, event_id: int) -> dict:
        data = await self._get(f"{ALBIONBB_API}/kills/{event_id}")
        if not isinstance(data, dict) or data.get("EventId") != event_id:
            raise AlbionError(f"AlbionBB devolvió un evento inválido para {event_id}.")
        return data

    async def player_battles(self, player_id: str, since: datetime) -> list[dict]:
        url = f"{BATTLES_API}/players/{player_id}/battles"
        params = {"limit": 50, "from": since.isoformat(timespec="seconds")}
        rows = []
        cursors = set()
        while True:
            page = await self._get(url, params)
            if (
                not isinstance(page, dict)
                or not isinstance(page.get("data"), list)
                or not isinstance(page.get("page"), dict)
                or not all(isinstance(row, dict) for row in page["data"])
            ):
                raise AlbionError(f"Historial de batallas inválido para {player_id}.")
            rows.extend(page["data"])
            if not page["page"].get("hasMore"):
                return rows
            cursor = page["page"].get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise AlbionError(f"Cursor de batallas inválido para {player_id}.")
            cursors.add(cursor)
            params["cursor"] = cursor

    async def archived_battle(self, battle_id: int, players: dict[str, str]) -> dict:
        response = await self._get(f"{BATTLES_API}/battles/{battle_id}")
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("participants"), list):
            raise AlbionError(f"Albion Battles devolvió un reporte inválido para {battle_id}.")
        return battle_report(data, players, indexed=True)

    async def gameinfo_battle(self, battle_id: int, players: dict[str, str]) -> dict:
        data = await self._get(f"{GAMEINFO}/battles/{battle_id}")
        if not isinstance(data, dict) or not isinstance(data.get("players"), dict):
            raise AlbionError(f"Gameinfo devolvió un reporte inválido para {battle_id}.")
        return battle_report(data, players, indexed=False)

    async def gold_price(self) -> int | None:
        now = monotonic()
        if self.gold_cache and now - self.gold_cache[0] < PRICE_TTL_SECONDS:
            return self.gold_cache[1]
        if self.session is None:
            return None
        try:
            rows = await self._get(f"{AODP_API}/gold.json", {"count": 1}, timeout_seconds=7)
            if isinstance(rows, list) and rows and int(rows[0].get("price") or 0) > 0:
                price = int(rows[0]["price"])
                self.gold_cache = (now, price)
                return price
        except AlbionError as exc:
            logger.debug("Precio del oro no disponible (%s)", exc)
        return self.gold_cache[1] if self.gold_cache else None

    async def item_prices(self, keys: list[tuple[str, int]]) -> dict[tuple[str, int], int]:
        now = monotonic()
        result: dict[tuple[str, int], int] = {}
        missing_types: set[str] = set()
        normalized: list[tuple[str, int]] = []

        for item_type, quality in keys:
            if not item_type or not re.fullmatch(r"[A-Z0-9_]+(?:@[0-4])?", item_type):
                continue
            q = max(1, min(5, int(quality or 1)))
            key = (item_type, q)
            normalized.append(key)
            cached = self.price_cache.get(key)
            if cached and now - cached[0] < PRICE_TTL_SECONDS:
                if cached[1] > 0:
                    result[key] = cached[1]
            else:
                missing_types.add(item_type)

        if missing_types and self.session is not None:
            unique_ids = sorted(missing_types)
            for start in range(0, len(unique_ids), 40):
                chunk = unique_ids[start : start + 40]
                joined = ",".join(quote(item, safe="@") for item in chunk)
                try:
                    rows = await self._get(
                        f"{AODP_API}/prices/{joined}.json",
                        {"locations": PRICE_LOCATIONS},
                        timeout_seconds=8,
                    )
                except AlbionError as exc:
                    logger.debug("Precios AODP no disponibles (%s)", exc)
                    continue
                if not isinstance(rows, list):
                    continue
                grouped: dict[tuple[str, int], list[int]] = {}
                by_item_any_q: dict[str, list[int]] = {}
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    iid = row.get("item_id")
                    q = int(row.get("quality") or 1)
                    sell = int(row.get("sell_price_min") or 0)
                    buy = int(row.get("buy_price_max") or 0)
                    price = sell if sell > 0 else buy
                    if iid and price > 0:
                        grouped.setdefault((iid, q), []).append(price)
                        by_item_any_q.setdefault(iid, []).append(price)
                for iid in chunk:
                    fallback_vals = by_item_any_q.get(iid, [])
                    fallback_price = int(median(fallback_vals)) if fallback_vals else 0
                    for q in range(1, 6):
                        vals = grouped.get((iid, q))
                        if vals:
                            est = int(min(vals) if len(vals) <= 2 else median(sorted(vals)[: max(2, len(vals) // 2 + 1)]))
                        else:
                            est = fallback_price
                        self.price_cache[(iid, q)] = (now, est)

        for key in normalized:
            cached = self.price_cache.get(key)
            if cached and cached[1] > 0:
                result[key] = cached[1]
        return result

    async def valuate_combat(self, event: dict) -> dict:
        keys: list[tuple[str, int]] = []
        for side in ("Killer", "Victim"):
            fighter = event.get(side) or {}
            for item in (fighter.get("Equipment") or {}).values():
                if item and item.get("Type"):
                    keys.append((item["Type"], int(item.get("Quality") or 1)))
        for item in (event.get("Victim") or {}).get("Inventory") or []:
            if item and item.get("Type"):
                keys.append((item["Type"], int(item.get("Quality") or 1)))

        prices, gold = await asyncio.gather(self.item_prices(keys), self.gold_price())

        def sum_equip(fighter: dict) -> int:
            total = 0
            for item in (fighter.get("Equipment") or {}).values():
                if not item or not item.get("Type"):
                    continue
                unit = prices.get((item["Type"], max(1, min(5, int(item.get("Quality") or 1)))), 0)
                total += unit * max(1, int(item.get("Count") or 1))
            return total

        killer_gear = sum_equip(event.get("Killer") or {})
        victim_gear = sum_equip(event.get("Victim") or {})

        loot_rows = []
        victim_bag = 0
        for item in (event.get("Victim") or {}).get("Inventory") or []:
            if not item or not item.get("Type"):
                continue
            q = max(1, min(5, int(item.get("Quality") or 1)))
            qty = max(1, int(item.get("Count") or 1))
            unit = prices.get((item["Type"], q), 0)
            subtotal = unit * qty
            victim_bag += subtotal
            loot_rows.append(
                {
                    "Type": item["Type"],
                    "Quality": q,
                    "Count": qty,
                    "unit_silver": unit,
                    "total_silver": subtotal,
                }
            )
        loot_rows.sort(key=lambda row: (row["total_silver"], row["Count"]), reverse=True)

        total_victim_loss = victim_gear + victim_bag
        gold_equiv = round(total_victim_loss / gold, 1) if gold and total_victim_loss > 0 else None
        return {
            "killer_gear": killer_gear,
            "victim_gear": victim_gear,
            "victim_bag": victim_bag,
            "total_victim_loss": total_victim_loss,
            "gold_price": gold,
            "gold_equiv": gold_equiv,
            "top_loot": loot_rows[:24],
            "item_prices": {f"{k[0]}|{k[1]}": v for k, v in prices.items()},
        }

    def _icon_disk_path(self, item_type: str, quality: int) -> Path | None:
        if self.icon_cache_dir is None:
            return None
        safe_name = item_type.replace("@", "_e")
        return self.icon_cache_dir / f"{safe_name}_q{quality}.png"

    async def item_icon(self, item_type: str, quality: int) -> bytes | None:
        if not re.fullmatch(r"[A-Z0-9_]+(?:@[0-4])?", item_type):
            return None
        q = max(1, min(5, int(quality or 1)))
        key = (item_type, q)
        if key in self.icons:
            self.icons.move_to_end(key)
            return self.icons[key]
        disk_path = self._icon_disk_path(item_type, q)
        if disk_path is not None and disk_path.exists():
            try:
                raw = disk_path.read_bytes()
                if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    self.icons[key] = raw
                    if len(self.icons) > 512:
                        self.icons.popitem(last=False)
                    return raw
            except OSError:
                pass
        if self.session is None:
            return None
        try:
            data = await self._get(
                f"{RENDER}/{quote(item_type, safe='@')}.png",
                {"size": 110, "quality": q},
                icon=True,
            )
        except Exception as exc:
            logger.debug("Icono de %s no disponible (%s)", item_type, exc)
            return None
        self.icons[key] = data
        if len(self.icons) > 512:
            self.icons.popitem(last=False)
        if disk_path is not None:
            try:
                disk_path.write_bytes(data)
            except OSError:
                pass
        return data

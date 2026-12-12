import asyncio
import logging
import re
from collections import OrderedDict
from datetime import datetime
from time import monotonic
from urllib.parse import quote, urlsplit

import aiohttp


GAMEINFO = "https://gameinfo.albiononline.com/api/gameinfo"
BATTLES_API = "https://albionbattles.com/api/v1/west"
BATTLES_WEB = "https://albionbattles.com/west/battles"
ALBIONBB_API = "https://api.albionbb.com/us"
ALBIONBB_WEB = "https://albionbb.com/battles"
KILLBOARD_WEB = "https://albiononline.com/killboard/kill"
RENDER = "https://render.albiononline.com/v1/item"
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


def compact_combat(event: dict) -> dict:
    result = {
        "EventId": int(event["EventId"]),
        "TimeStamp": event["TimeStamp"],
        "TotalVictimKillFame": int(event.get("TotalVictimKillFame") or 0),
    }
    for side in ("Killer", "Victim"):
        fighter = event.get(side) or {}
        result[side] = {
            "Id": fighter.get("Id"),
            "Name": fighter.get("Name") or "Desconocido",
            "GuildName": fighter.get("GuildName"),
            "AverageItemPower": round(fighter.get("AverageItemPower") or 0),
            "Equipment": {
                slot: {"Type": item["Type"], "Quality": item.get("Quality") or 1}
                for slot, item in (fighter.get("Equipment") or {}).items()
                if item and item.get("Type")
            },
        }
    return result


def battle_report(data: dict, players: dict[str, str], *, indexed: bool) -> dict:
    roster = data.get("participants") if indexed else (data.get("players") or {}).values()
    roster = list(roster or [])
    participants = {
        player["id"]: {
            "name": player.get("name") or players[player["id"]],
            "guild": player.get("guildName"),
            "kills": int(player.get("kills") or 0),
            "deaths": int(player.get("deaths") or 0),
            "fame": int(player.get("killFame") or 0),
            **{
                field: int(player[field])
                for field in ("damage", "healing", "assists")
                if player.get(field) is not None
            },
        }
        for player in roster
        if player.get("id") in players
    }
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
    }
    if data.get("timeout"):
        report["timeout"] = data["timeout"]
    return report


class AlbionClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.paused_until: dict[str, float] = {}
        self.icons: OrderedDict[tuple[str, int], bytes] = OrderedDict()

    async def _get(self, url: str, params: dict | None = None, *, icon: bool = False):
        host = urlsplit(url).netloc
        error = None
        for attempt in range(2):
            if monotonic() < self.paused_until.get(host, 0):
                raise AlbionError(f"{host} pidió esperar por límite de solicitudes.")
            try:
                timeout = aiohttp.ClientTimeout(total=8 if icon else 18, sock_connect=5)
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
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                error = str(exc) or type(exc).__name__
            if attempt == 0:
                await asyncio.sleep(1)
        raise AlbionError(f"{host} no respondió correctamente para {urlsplit(url).path} ({error}).")

    async def _list(self, url: str, params: dict | None = None) -> list[dict]:
        data = await self._get(url, params)
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise AlbionError(f"Respuesta inesperada de {url}.")
        return data

    async def player_combat(self, player_id: str, role: str) -> list[dict]:
        return await self._list(f"{GAMEINFO}/players/{player_id}/{role}")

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

    async def item_icon(self, item_type: str, quality: int) -> bytes | None:
        if not re.fullmatch(r"[A-Z0-9_]+(?:@[0-4])?", item_type):
            return None
        key = (item_type, quality)
        if key in self.icons:
            self.icons.move_to_end(key)
            return self.icons[key]
        try:
            data = await self._get(
                f"{RENDER}/{quote(item_type, safe='@')}.png",
                {"size": 80, "quality": quality},
                icon=True,
            )
        except AlbionError as exc:
            logger.debug("Icono de %s no disponible (%s)", item_type, exc)
            return None
        self.icons[key] = data
        if len(self.icons) > 256:
            self.icons.popitem(last=False)
        return data

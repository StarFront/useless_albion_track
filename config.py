import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent


def read_players(path: Path) -> dict[str, str]:
    entries = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, dict) or not entries:
        raise ValueError("players.json debe contener nombres e IDs de Albion Américas.")
    players = {}
    names = set()
    for name, player_id in entries.items():
        if not name.strip() or not isinstance(player_id, str) or not re.fullmatch(r"[\w-]{22}", player_id, re.ASCII):
            raise ValueError(f"Nombre o ID de Albion inválido para {name!r} en players.json.")
        if player_id in players or name.casefold() in names:
            raise ValueError(f"Jugador duplicado en players.json: {name}.")
        players[player_id] = name
        names.add(name.casefold())
    return players


def read_int(name: str, default: int | None, minimum: int, maximum: int) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} debe ser un número entero.") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} debe estar entre {minimum} y {maximum}.")
    return value


@dataclass(frozen=True)
class Settings:
    token: str
    guild_id: int | None
    players: dict[str, str]
    battle_min_players: int
    kill_poll_seconds: int
    battle_poll_seconds: int
    background: Path = ROOT / "killbotfoto.jpg"
    database: Path = ROOT / "data" / "botmeh.sqlite3"

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv(ROOT / ".env")
        return cls(
            token=os.getenv("DISCORD_TOKEN", "").strip(),
            guild_id=read_int("DISCORD_GUILD_ID", None, 1, 2**64 - 1),
            players=read_players(ROOT / "players.json"),
            battle_min_players=read_int("BATTLE_MIN_PLAYERS", 20, 2, 500),
            kill_poll_seconds=read_int("KILL_POLL_SECONDS", 60, 30, 1800),
            battle_poll_seconds=read_int("BATTLE_POLL_SECONDS", 120, 60, 1800),
        )

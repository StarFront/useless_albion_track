import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class Destination:
    guild_id: int
    channel_id: int
    since: float


@dataclass(frozen=True)
class GuildConfig:
    roast_level: str = "acido"  # suave | acido | despiadado
    enable_silver: bool = True
    enable_polls: bool = True
    enable_streaks: bool = True
    enable_tourist_alert: bool = True
    spoiler_humiliation: bool = False


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """
            PRAGMA journal_mode = WAL;

            CREATE TABLE IF NOT EXISTS destinations (
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                since REAL NOT NULL,
                PRIMARY KEY (guild_id, kind)
            );
            CREATE TABLE IF NOT EXISTS activity (
                kind TEXT NOT NULL,
                id INTEGER NOT NULL,
                occurred_at REAL NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (kind, id)
            );
            CREATE INDEX IF NOT EXISTS activity_by_time
                ON activity (kind, occurred_at, id);
            CREATE TABLE IF NOT EXISTS deliveries (
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                activity_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, kind, activity_id)
            );
            CREATE TABLE IF NOT EXISTS combat_scans (
                player_id TEXT PRIMARY KEY,
                checked_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id INTEGER PRIMARY KEY,
                roast_level TEXT NOT NULL DEFAULT 'acido',
                enable_silver INTEGER NOT NULL DEFAULT 1,
                enable_polls INTEGER NOT NULL DEFAULT 1,
                enable_streaks INTEGER NOT NULL DEFAULT 1,
                enable_tourist_alert INTEGER NOT NULL DEFAULT 1,
                spoiler_humiliation INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS polls (
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                activity_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (guild_id, kind, activity_id)
            );
            """
        )

    def close(self) -> None:
        self.db.close()

    def set_channels(self, guild_id: int, combat: int, battle: int, since: datetime) -> None:
        with self.db:
            self.db.executemany(
                """
                INSERT INTO destinations (guild_id, kind, channel_id, since) VALUES (?, ?, ?, ?)
                ON CONFLICT (guild_id, kind) DO UPDATE SET channel_id = excluded.channel_id
                """,
                [(guild_id, "combat", combat, since.timestamp()), (guild_id, "battle", battle, since.timestamp())],
            )

    def destinations(self, kind: str) -> list[Destination]:
        return [
            Destination(*row)
            for row in self.db.execute(
                "SELECT guild_id, channel_id, since FROM destinations WHERE kind = ?", (kind,)
            )
        ]

    def channel_id(self, guild_id: int, kind: str) -> int | None:
        row = self.db.execute(
            "SELECT channel_id FROM destinations WHERE guild_id = ? AND kind = ?", (guild_id, kind)
        ).fetchone()
        return row[0] if row else None

    def get_guild_config(self, guild_id: int | None) -> GuildConfig:
        if guild_id is None:
            return GuildConfig()
        row = self.db.execute(
            """
            SELECT roast_level, enable_silver, enable_polls, enable_streaks,
                   enable_tourist_alert, spoiler_humiliation
            FROM guild_config WHERE guild_id = ?
            """,
            (guild_id,),
        ).fetchone()
        if not row:
            return GuildConfig()
        level = row[0] if row[0] in {"suave", "acido", "despiadado"} else "acido"
        return GuildConfig(
            roast_level=level,
            enable_silver=bool(row[1]),
            enable_polls=bool(row[2]),
            enable_streaks=bool(row[3]),
            enable_tourist_alert=bool(row[4]),
            spoiler_humiliation=bool(row[5]),
        )

    def set_guild_config(self, guild_id: int, config: GuildConfig) -> None:
        level = config.roast_level if config.roast_level in {"suave", "acido", "despiadado"} else "acido"
        with self.db:
            self.db.execute(
                """
                INSERT INTO guild_config (
                    guild_id, roast_level, enable_silver, enable_polls,
                    enable_streaks, enable_tourist_alert, spoiler_humiliation
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (guild_id) DO UPDATE SET
                    roast_level = excluded.roast_level,
                    enable_silver = excluded.enable_silver,
                    enable_polls = excluded.enable_polls,
                    enable_streaks = excluded.enable_streaks,
                    enable_tourist_alert = excluded.enable_tourist_alert,
                    spoiler_humiliation = excluded.spoiler_humiliation
                """,
                (
                    guild_id,
                    level,
                    int(config.enable_silver),
                    int(config.enable_polls),
                    int(config.enable_streaks),
                    int(config.enable_tourist_alert),
                    int(config.spoiler_humiliation),
                ),
            )

    def get(self, kind: str, activity_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT payload FROM activity WHERE kind = ? AND id = ?", (kind, activity_id)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def record(self, kind: str, activity_id: int, occurred_at: datetime, payload: dict) -> None:
        with self.db:
            self.db.execute(
                """
                INSERT INTO activity (kind, id, occurred_at, payload) VALUES (?, ?, ?, ?)
                ON CONFLICT (kind, id) DO UPDATE
                SET occurred_at = excluded.occurred_at, payload = excluded.payload
                """,
                (kind, activity_id, occurred_at.timestamp(), json.dumps(payload, ensure_ascii=False)),
            )

    def recent_battles(self, since: datetime) -> list[dict]:
        rows = self.db.execute(
            """
            SELECT payload FROM activity WHERE kind = 'battle' AND occurred_at >= ?
            ORDER BY occurred_at DESC, id DESC
            """,
            (since.timestamp(),),
        )
        return [json.loads(payload) for (payload,) in rows]

    def recent_combats(self, since: datetime | None = None, *, limit: int = 200) -> list[dict]:
        if since is None:
            rows = self.db.execute(
                """
                SELECT payload FROM activity WHERE kind = 'combat'
                ORDER BY occurred_at DESC, id DESC LIMIT ?
                """,
                (limit,),
            )
        else:
            rows = self.db.execute(
                """
                SELECT payload FROM activity WHERE kind = 'combat' AND occurred_at >= ?
                ORDER BY occurred_at DESC, id DESC LIMIT ?
                """,
                (since.timestamp(), limit),
            )
        return [json.loads(payload) for (payload,) in rows]

    def player_recent_combats(self, player_id: str, *, limit: int = 30) -> list[dict]:
        result = []
        for event in self.recent_combats(limit=max(limit * 8, 250)):
            killer_id = (event.get("Killer") or {}).get("Id")
            victim_id = (event.get("Victim") or {}).get("Id")
            if killer_id == player_id or victim_id == player_id:
                result.append(event)
                if len(result) >= limit:
                    break
        return result

    def count_activity(self, kind: str) -> int:
        row = self.db.execute("SELECT COUNT(*) FROM activity WHERE kind = ?", (kind,)).fetchone()
        return int(row[0]) if row else 0

    def pending(
        self, kind: str, destination: Destination, eligible: Callable[[dict], bool], *, limit: int = 10
    ) -> list[tuple[int, dict]]:
        rows = self.db.execute(
            """
            SELECT a.id, a.payload FROM activity a
            LEFT JOIN deliveries d ON d.kind = a.kind AND d.activity_id = a.id AND d.guild_id = ?
            WHERE a.kind = ? AND a.occurred_at >= ? AND d.activity_id IS NULL
            ORDER BY a.occurred_at ASC, a.id ASC
            """,
            (destination.guild_id, kind, destination.since),
        )
        pending = []
        for activity_id, payload in rows:
            event = json.loads(payload)
            if eligible(event):
                pending.append((activity_id, event))
                if len(pending) >= limit:
                    break
        return pending

    def mark_sent(self, guild_id: int, kind: str, activity_id: int, message_id: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?, ?)",
                (guild_id, kind, activity_id, message_id),
            )

    def record_poll(self, guild_id: int, kind: str, activity_id: int, message_id: int, created_at: datetime) -> None:
        with self.db:
            self.db.execute(
                """
                INSERT OR REPLACE INTO polls (guild_id, kind, activity_id, message_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (guild_id, kind, activity_id, message_id, created_at.timestamp()),
            )

    def get_poll_message_id(self, guild_id: int, kind: str, activity_id: int) -> int | None:
        row = self.db.execute(
            "SELECT message_id FROM polls WHERE guild_id = ? AND kind = ? AND activity_id = ?",
            (guild_id, kind, activity_id),
        ).fetchone()
        return int(row[0]) if row else None

    def last_combat_scan(self, player_id: str) -> float | None:
        row = self.db.execute(
            "SELECT checked_at FROM combat_scans WHERE player_id = ?", (player_id,)
        ).fetchone()
        return row[0] if row else None

    def mark_combat_scan(self, player_id: str, scanned_at: datetime) -> None:
        with self.db:
            self.db.execute(
                """
                INSERT INTO combat_scans VALUES (?, ?)
                ON CONFLICT (player_id) DO UPDATE SET checked_at = excluded.checked_at
                """,
                (player_id, scanned_at.timestamp()),
            )

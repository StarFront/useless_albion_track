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

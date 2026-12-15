import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from albion import AlbionClient, battle_report, parse_time
from cogs.activity import Activity
from config import Settings
from storage import Store
from tracking import Tracking


def combat(event_id, when, killer="a", victim="otro"):
    return {
        "EventId": event_id,
        "TimeStamp": when.isoformat(),
        "Killer": {"Id": killer, "Name": "Alfa"},
        "Victim": {"Id": victim, "Name": "Beta"},
    }


def archived_battle(battle_id, when):
    return {
        "id": str(battle_id),
        "startTime": when.isoformat(),
        "endTime": (when + timedelta(seconds=30)).isoformat(),
        "totalPlayers": 35,
        "totalKills": 12,
        "completeness": "complete",
        "participants": [
            {"id": "a", "name": "Alfa", "kills": 2, "deaths": 0, "damage": "4684", "role": "melee"},
            {"id": "b", "name": "Beta", "kills": 0, "deaths": 0, "healing": "22091", "assists": 4, "role": "healer"},
            {"id": "c", "name": "Gamma", "kills": 1, "deaths": 2, "role": "ranged"},
        ],
    }


class TimestampTests(unittest.TestCase):
    def test_parses_timestamps_from_gameinfo_albionbb_and_albion_battles(self):
        samples = {
            "2026-09-26T22:52:37.307301100Z": 307301,
            "2026-09-26T22:52:37.307Z": 307000,
            "2026-09-26 22:52:37.307301+00": 307301,
            "2026-09-26 22:52:37.3+00": 300000,
            "2026-09-26T17:52:37-05": 0,
        }
        for raw, microsecond in samples.items():
            with self.subTest(raw=raw):
                expected = datetime(2026, 9, 26, 22, 52, 37, microsecond, tzinfo=timezone.utc)
                self.assertEqual(parse_time(raw), expected)

    def test_rejects_timestamps_without_timezone(self):
        with self.assertRaises(ValueError):
            parse_time("2026-09-26T22:52:37")


class TrackingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "activity.sqlite3"
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.players = {"a": "Alfa", "b": "Beta"}
        self.settings = Settings("", None, self.players, 20, 60, 120)
        self.now = datetime.now(timezone.utc)

    async def test_combat_recovers_truncated_feed_and_verifies_player_id(self):
        async def gameinfo(player_id, role):
            if player_id == "a" and role == "kills":
                return [combat(i, self.now - timedelta(seconds=i), victim="b") for i in range(1, 11)]
            if player_id == "b" and role == "deaths":
                return [combat(1, self.now - timedelta(seconds=1), victim="b")]
            return []

        previous = self.now - timedelta(minutes=1)
        self.store.mark_combat_scan("a", previous)
        page_one = [combat(i, self.now - timedelta(seconds=i)) for i in range(1, 21)]
        page_two = [combat(21, self.now - timedelta(seconds=21))]

        async def archive_detail(event_id):
            killer = "otro" if event_id == 20 else "a"
            return combat(event_id, self.now - timedelta(seconds=event_id), killer=killer)

        client = SimpleNamespace(
            player_combat=AsyncMock(side_effect=gameinfo),
            archive_combat_page=AsyncMock(side_effect=[page_one, page_two]),
            archive_combat_detail=AsyncMock(side_effect=archive_detail),
        )
        tracking = Tracking(self.settings, client, self.store)
        await tracking.collect_combat()

        self.assertEqual(client.archive_combat_page.await_count, 2)
        self.assertIsNotNone(self.store.get("combat", 21))
        self.assertIsNone(self.store.get("combat", 20))
        self.assertEqual(self.store.get("combat", 1)["Victim"]["Id"], "b")
        total = self.store.db.execute("SELECT COUNT(*) FROM activity WHERE kind = 'combat'").fetchone()[0]
        self.assertEqual(total, 20)

    async def test_battle_includes_healer_and_deduplicates_across_player_histories(self):
        battle_id = 123
        data = archived_battle(battle_id, self.now - timedelta(minutes=6))
        client = SimpleNamespace(
            player_battles=AsyncMock(return_value=[
                {
                    "battleId": str(battle_id),
                    "battleTotalPlayers": data["totalPlayers"],
                    "occurredAt": data["startTime"],
                    "completeness": "complete",
                },
                {
                    "battleId": "24",
                    "battleTotalPlayers": 14,
                    "occurredAt": data["startTime"],
                    "completeness": "complete",
                },
                {
                    "battleId": "25",
                    "battleTotalPlayers": 45,
                    "occurredAt": data["startTime"],
                    "completeness": "partial",
                },
            ]),
            archived_battle=AsyncMock(return_value=battle_report(data, self.players, indexed=True)),
        )
        tracking = Tracking(self.settings, client, self.store)
        await tracking.collect_battles()
        await tracking.collect_battles()

        client.archived_battle.assert_awaited_once_with(battle_id, self.players)
        reports = tracking.recent_battles(self.now - timedelta(days=1))
        self.assertEqual(len(reports), 1)
        self.assertEqual(set(reports[0]["participants"]), {"a", "b"})
        healer = reports[0]["participants"]["b"]
        self.assertEqual((healer["kills"], healer["deaths"], healer["healing"]), (0, 0, 22091))

    async def test_battle_history_follows_cursor(self):
        requests = []

        async def get(url, params):
            requests.append(params.copy())
            if "cursor" not in params:
                return {"data": [{"battleId": "3"}], "page": {"hasMore": True, "nextCursor": "next"}}
            return {"data": [{"battleId": "1"}], "page": {"hasMore": False}}

        client = AlbionClient(None)
        client._get = AsyncMock(side_effect=get)
        events = await client.player_battles("a", self.now)
        self.assertEqual([entry["battleId"] for entry in events], ["3", "1"])
        self.assertEqual(requests[1]["cursor"], "next")
        self.assertEqual(requests[0]["from"], requests[1]["from"])

    async def test_failed_delivery_retries_then_restart_skips_sent_and_old_reports(self):
        payload = battle_report(archived_battle(2, self.now), self.players, indexed=True)
        old = battle_report(archived_battle(1, self.now - timedelta(hours=1)), self.players, indexed=True)
        self.store.set_channels(42, 8, 9, self.now - timedelta(minutes=1))
        self.store.record("battle", 1, self.now - timedelta(hours=1), old)
        self.store.record("battle", 2, self.now, payload)
        channel = Mock(spec=discord.TextChannel)
        channel.id = 9
        channel.guild = SimpleNamespace(id=42, me=object())
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
        error = discord.HTTPException(SimpleNamespace(status=502, reason="Bad gateway"), "Intenta de nuevo")
        channel.send = AsyncMock(side_effect=[error, SimpleNamespace(id=151)])
        bot = SimpleNamespace(settings=self.settings, tracking=None, store=self.store, get_channel=Mock(return_value=channel))
        activity = Activity(bot)
        with self.assertLogs("cogs.activity", level="WARNING"):
            await activity.publish("battle")
        await activity.publish("battle")
        await activity.publish("battle")

        self.assertEqual(channel.send.await_count, 2)
        first, second = channel.send.await_args_list
        self.assertEqual(first.kwargs["nonce"], second.kwargs["nonce"])
        sent_view = second.kwargs["view"]
        self.assertTrue(sent_view.has_components_v2())
        self.assertIn("Batalla #2", str(sent_view.to_components()))
        restarted = Store(self.path)
        try:
            bot.store = restarted
            await Activity(bot).publish("battle")
            self.assertEqual(channel.send.await_count, 2)
        finally:
            restarted.close()

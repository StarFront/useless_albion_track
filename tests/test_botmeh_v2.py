import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from albion import AlbionClient, battle_report, compact_combat, compact_profile
from config import ROOT, Settings
from emojis import EmojiBank
from items_catalog import classify_weapon_role, is_gathering_item, parse_item_type
from satire import (
    compute_squad_awards,
    diagnose_battle,
    diagnose_combat,
    diagnose_duel,
    diagnose_profile,
)
from storage import GuildConfig, Store
from tracking import Tracking
from views import (
    PERSISTENT_DYNAMIC_ITEMS,
    BattleBrowserLayoutView,
    BattleFileLayout,
    BattleGuildsLayout,
    BattleLayoutView,
    BattleLeadersLayout,
    BotmehConfigModal,
    CombatAutopsyLayout,
    CombatHistoryBrowserView,
    CombatLayoutView,
    CombatLootLayout,
    CommandCenterLayoutView,
    DossierLayoutView,
    DuelLayoutView,
    build_tribunal_poll,
)
from visuals import (
    build_application_emoji_assets,
    render_battle_infographic,
    render_combat_card,
    render_dossier_card,
    render_duel_card,
    render_loot_board,
    render_squad_board,
)


BACKGROUND = ROOT / "killbotfoto.jpg"


def sample_raw_combat(
    event_id: int = 9001,
    *,
    killer_id: str = "p1",
    victim_id: str = "enemy",
    killer_ip: int = 1420,
    victim_ip: int = 1150,
    num_parts: int = 2,
    fame: int = 540_000,
    gatherer_victim: bool = False,
) -> dict:
    inv = [
        {"Type": "T6_ORE_LEVEL1@1", "Count": 14, "Quality": 1},
        {"Type": "T5_2H_TOOL_PICK", "Count": 1, "Quality": 1},
        {"Type": "T4_2H_TOOL_SICKLE", "Count": 1, "Quality": 1},
        {"Type": "T6_2H_TOOL_KNIFE", "Count": 1, "Quality": 1},
    ] if gatherer_victim else [
        {"Type": "T7_POTION_HEAL", "Count": 5, "Quality": 1},
    ]
    return {
        "EventId": event_id,
        "TimeStamp": "2026-12-14T20:10:00Z",
        "BattleId": event_id,
        "KillArea": "OPEN_WORLD",
        "Type": "KILL",
        "TotalVictimKillFame": fame,
        "numberOfParticipants": num_parts,
        "groupMemberCount": num_parts,
        "Killer": {
            "Id": killer_id,
            "Name": "Hnaz26" if killer_id == "p1" else "EnemigoAlfa",
            "GuildName": "Smogged",
            "AllianceName": "TIMBA",
            "AverageItemPower": killer_ip,
            "Equipment": {
                "MainHand": {"Type": "T6_2H_LONGBOW@1", "Quality": 4, "Count": 1},
                "Head": {"Type": "T5_HEAD_CLOTH_SET3@2", "Quality": 3, "Count": 1},
                "Armor": {"Type": "T6_ARMOR_LEATHER_SET1@1", "Quality": 4, "Count": 1},
                "Shoes": {"Type": "T6_SHOES_LEATHER_SET1@1", "Quality": 3, "Count": 1},
                "Cape": {"Type": "T4_CAPEITEM_SMUGGLER@2", "Quality": 4, "Count": 1},
                "Mount": {"Type": "T5_MOUNT_HORSE", "Quality": 2, "Count": 1},
                "Potion": {"Type": "T6_POTION_COOLDOWN", "Quality": 1, "Count": 4},
                "Food": {"Type": "T8_MEAL_STEW@1", "Quality": 1, "Count": 1},
            },
        },
        "Victim": {
            "Id": victim_id,
            "Name": "LunnaCYA" if victim_id == "p2" else "RecolectorTriste",
            "GuildName": "Smogg",
            "AllianceName": "TIMBA",
            "AverageItemPower": victim_ip,
            "Equipment": {
                "MainHand": {"Type": "T6_MAIN_AXE@1", "Quality": 2, "Count": 1},
                "OffHand": {"Type": "T4_OFF_TORCH@1", "Quality": 2, "Count": 1},
                "Armor": {"Type": "T5_ARMOR_GATHERER_ORE@1" if gatherer_victim else "T6_ARMOR_PLATE_SET1@2", "Quality": 2, "Count": 1},
                "Bag": {"Type": "T6_BAG", "Quality": 3, "Count": 1},
                "Food": {"Type": "T3_MEAL_PIE", "Quality": 1, "Count": 9},
            },
            "Inventory": inv,
        },
        "Participants": [
            {
                "Id": killer_id,
                "Name": "Hnaz26" if killer_id == "p1" else "EnemigoAlfa",
                "GuildName": "Smogged",
                "AverageItemPower": killer_ip,
                "DamageDone": 2400,
                "SupportHealingDone": 0,
                "Equipment": {"MainHand": {"Type": "T6_2H_LONGBOW@1"}},
            },
            {
                "Id": "p2",
                "Name": "LunnaCYA",
                "GuildName": "Smogg",
                "AverageItemPower": 1350,
                "DamageDone": 1200,
                "SupportHealingDone": 350,
                "Equipment": {"MainHand": {"Type": "T6_2H_DUALMACE_AVALON@1"}},
            },
        ][:num_parts],
    }


def sample_raw_battle(battle_id: int = 777, *, tourist_only: bool = True) -> dict:
    return {
        "id": str(battle_id),
        "startTime": "2026-12-14 01:00:00+00",
        "endTime": "2026-12-14 01:03:20+00",
        "clusterName": " Arthur's Rest",
        "totalFame": "4250000",
        "totalKills": 18,
        "totalPlayers": 48,
        "completeness": "complete",
        "guilds": [
            {"name": "Smogg", "allianceName": "TIMBA", "totalPlayers": 22, "kills": 14, "deaths": 2, "killFame": "3600000", "damage": "48000", "healing": "32000", "averageItemPower": 1540},
            {"name": "Rivales", "allianceName": "FOE", "totalPlayers": 26, "kills": 4, "deaths": 16, "killFame": "650000", "damage": "29000", "healing": "18000", "averageItemPower": 1480},
        ],
        "alliances": [
            {"name": "TIMBA", "totalPlayers": 22, "kills": 14, "deaths": 2, "killFame": "3600000"},
            {"name": "FOE", "totalPlayers": 26, "kills": 4, "deaths": 16, "killFame": "650000"},
        ],
        "participants": [
            {
                "id": "p1",
                "name": "Hnaz26",
                "guildName": "Smogg",
                "allianceName": "TIMBA",
                "kills": 0 if tourist_only else 5,
                "deaths": 0,
                "assists": 0 if tourist_only else 9,
                "killFame": "0" if tourist_only else "1400000",
                "damage": "0" if tourist_only else "24500",
                "healing": "0",
                "averageItemPower": 1520,
                "role": "ranged",
                "equipment": {"MainHand": {"Type": "T8_2H_LONGBOW@2", "Count": 1}},
            }
        ],
        "events": [
            {
                "id": "9010",
                "occurredAt": "2026-12-14 01:01:10+00",
                "killerId": "p1",
                "killerName": "Hnaz26",
                "victimId": "x1",
                "victimName": "Enemigo1",
                "deathFame": "380000",
            }
        ],
        "analytics": {
            "leaders": {
                "damage": {"id": "p1", "name": "Hnaz26", "guildName": "Smogg", "damage": "24500", "equipment": {"MainHand": {"Type": "T8_2H_LONGBOW@2"}}},
                "mostExpensiveDeath": {"eventId": "9010", "playerId": "x1", "playerName": "Enemigo1", "fame": "980000"},
            },
            "roleDistribution": {
                "values": [
                    {"id": "ranged", "name": "ranged", "value": 18},
                    {"id": "tank", "name": "tank", "value": 12},
                    {"id": "healer", "name": "healer", "value": 10},
                    {"id": "support", "name": "support", "value": 8},
                ]
            },
            "timeline": {
                "series": [
                    {
                        "id": "TIMBA",
                        "name": "TIMBA",
                        "points": [
                            ["2026-12-14 01:00:20+00", 3],
                            ["2026-12-14 01:01:30+00", 9],
                            ["2026-12-14 01:03:00+00", 14],
                        ],
                    },
                    {
                        "id": "FOE",
                        "name": "FOE",
                        "points": [
                            ["2026-12-14 01:00:40+00", 2],
                            ["2026-12-14 01:02:30+00", 4],
                        ],
                    },
                ]
            },
        },
    }


def sample_profile(pid: str = "p1", name: str = "Hnaz26", *, ratio: float = 1.96, craft: int = 58_000_000) -> dict:
    return compact_profile(
        {
            "Id": pid,
            "Name": name,
            "GuildName": "Smogged",
            "AllianceName": "TIMBA",
            "KillFame": 590_000_000 if ratio > 1 else 190_000_000,
            "DeathFame": 301_000_000,
            "FameRatio": ratio,
            "LifetimeStatistics": {
                "PvE": {
                    "Total": 3_400_000_000,
                    "Avalon": 2_100_000_000,
                    "Outlands": 500_000_000,
                    "Mists": 185_000_000,
                    "Hellgate": 36_000_000,
                    "CorruptedDungeon": 15_000_000,
                    "Royal": 29_000_000,
                },
                "Gathering": {"All": {"Total": 6_000_000}},
                "Crafting": {"Total": craft},
                "FishingFame": 12_000,
                "FarmingFame": 2_000_000,
                "CrystalLeague": 0,
            },
        }
    )


class CatalogAndSatireTests(unittest.TestCase):
    def setUp(self):
        self.players = {"p1": "Hnaz26", "p2": "LunnaCYA"}

    def test_spanish_item_catalog_and_enchanted_resources(self):
        bow = parse_item_type("T6_2H_LONGBOW@1")
        self.assertEqual(bow.tier_code, "T6.1")
        self.assertEqual(bow.short_name, "Arco largo")

        ore = parse_item_type("T6_ORE_LEVEL1@1")
        self.assertEqual(ore.tier_code, "T6.1")
        self.assertIn("runita", ore.short_name.lower())

        self.assertEqual(classify_weapon_role("T7_MAIN_NATURESTAFF@1")[0], "Healer")
        self.assertEqual(classify_weapon_role("T8_MAIN_HAMMER")[0], "Tank")
        self.assertTrue(is_gathering_item("T6_2H_TOOL_PICK"))

    def test_satire_combat_modes_and_betrayal(self):
        gatherer_ev = compact_combat(sample_raw_combat(gatherer_victim=True, num_parts=2))
        d1 = diagnose_combat(gatherer_ev, self.players)
        self.assertEqual(d1.outcome, "squad_kill")
        self.assertEqual(d1.stamp, "CAZA RECOLECTOR")

        betrayal_ev = compact_combat(sample_raw_combat(killer_id="p1", victim_id="p2", num_parts=1))
        d2 = diagnose_combat(betrayal_ev, self.players)
        self.assertEqual(d2.outcome, "betrayal")
        self.assertEqual(d2.stamp, "FUEGO AMIGO")

        humiliation_ev = compact_combat(
            sample_raw_combat(killer_id="enemy", victim_id="p2", killer_ip=1100, victim_ip=1450, num_parts=1, fame=1_800_000)
        )
        d3 = diagnose_combat(
            humiliation_ev,
            self.players,
            roast_level="despiadado",
            streak={"death_streak": 4, "kill_streak": 0},
            spoiler_humiliation=True,
        )
        self.assertEqual(d3.outcome, "death")
        self.assertGreaterEqual(d3.meh_score, 75)
        self.assertTrue(d3.should_spoiler)
        self.assertTrue(any("TILT" in t for t in d3.tags))

    def test_satire_battle_singular_and_plural_tourist_grammar(self):
        rep_single = battle_report(sample_raw_battle(tourist_only=True), self.players, indexed=True)
        diag_s = diagnose_battle(rep_single, self.players)
        self.assertEqual(diag_s.tourists, ("Hnaz26",))
        self.assertIn("firmó planilla", diag_s.card_quote)

        raw_two = sample_raw_battle(tourist_only=True)
        raw_two["participants"].append(
            {"id": "p2", "name": "LunnaCYA", "kills": 0, "deaths": 0, "damage": "0", "healing": "0", "role": "tank"}
        )
        rep_plural = battle_report(raw_two, self.players, indexed=True)
        diag_p = diagnose_battle(rep_plural, self.players)
        self.assertEqual(len(diag_p.tourists), 2)
        self.assertIn("firmaron planilla", diag_p.card_quote)


class VisualsAndComponentsV2Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "botmeh.sqlite3")
        self.addCleanup(self.store.close)
        self.players = {"p1": "Hnaz26", "p2": "LunnaCYA"}
        self.settings = Settings("", None, self.players, 20, 60, 120)
        self.emojis = EmojiBank(BACKGROUND)

    def _assert_png(self, data: bytes, min_w: int = 800, min_h: int = 300) -> tuple[int, int]:
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(BytesIO(data)) as img:
            w, h = img.size
            self.assertGreaterEqual(w, min_w)
            self.assertGreaterEqual(h, min_h)
            return w, h

    def test_all_six_visual_renderers_and_emoji_assets_produce_valid_pngs(self):
        ev = compact_combat(sample_raw_combat(gatherer_victim=True))
        ev["Valuation"] = {
            "killer_gear": 850_000,
            "victim_gear": 220_000,
            "victim_bag": 310_000,
            "total_victim_loss": 530_000,
            "gold_price": 9900,
            "gold_equiv": 53.5,
            "top_loot": [
                {"Type": "T6_ORE_LEVEL1@1", "Quality": 1, "Count": 14, "unit_silver": 1800, "total_silver": 25200}
            ],
            "item_prices": {},
        }
        self._assert_png(render_combat_card(ev, self.players, BACKGROUND, {}), 1280, 720)
        self._assert_png(render_loot_board(ev, ev["Valuation"], BACKGROUND, {}), 1180, 350)

        rep = battle_report(sample_raw_battle(tourist_only=False), self.players, indexed=True)
        self._assert_png(render_battle_infographic(rep, self.players, BACKGROUND, {}), 1280, 680)

        p1 = sample_profile("p1", "Hnaz26", ratio=1.96)
        p2 = sample_profile("p2", "LunnaCYA", ratio=0.73, craft=526_000_000)
        dp1 = diagnose_profile(p1, {"battles": 8, "kills": 12, "deaths": 3, "assists": 20, "damage": 90000, "healing": 0, "avg_ip": 1450, "tourist_battles": 1})
        self._assert_png(
            render_dossier_card(
                p1,
                dp1,
                BACKGROUND,
                {},
                battle_summary={"battles": 8, "kills": 12, "deaths": 3, "assists": 20, "damage": 90000, "healing": 0, "avg_ip": 1450, "tourist_battles": 1},
                recent_weapons=["T6_2H_LONGBOW@1", "T8_2H_KNUCKLES_SET2"],
            ),
            1240,
            720,
        )

        duel_diag = diagnose_duel(p1, p2)
        self._assert_png(render_duel_card(p1, p2, duel_diag, BACKGROUND), 1240, 650)

        awards = compute_squad_awards([p1, p2], [])
        rows = [
            {"name": "Hnaz26", "sub": "Smogged [TIMBA]", "score": 590, "metric_top": "590M KF", "metric_bottom": "Ratio 1.96"},
            {"name": "LunnaCYA", "sub": "Smogg [TIMBA]", "score": 190, "metric_top": "190M KF", "metric_bottom": "Ratio 0.73"},
        ]
        self._assert_png(render_squad_board("Salón", "Subtítulo", rows, awards, BACKGROUND, {}), 1280, 400)

        assets = build_application_emoji_assets(BACKGROUND)
        self.assertIn("botmeh_gato", assets)
        self._assert_png(assets["botmeh_gato"], 128, 128)

    def test_components_v2_layouts_modals_polls_and_dynamic_items_serialize(self):
        ev = compact_combat(sample_raw_combat())
        diag_c = diagnose_combat(ev, self.players)
        rep = battle_report(sample_raw_battle(), self.players, indexed=True)
        diag_b = diagnose_battle(rep, self.players)
        p1 = sample_profile("p1", "Hnaz26")
        p2 = sample_profile("p2", "LunnaCYA", ratio=0.73)
        dp1 = diagnose_profile(p1)
        dd = diagnose_duel(p1, p2)

        client = AlbionClient(None)
        tracking = Tracking(self.settings, client, self.store)
        bot_stub = SimpleNamespace(
            settings=self.settings,
            store=self.store,
            tracking=tracking,
            albion=client,
            emoji_bank=self.emojis,
        )

        views_to_verify = [
            CombatLayoutView(ev, diag_c, "kill.png", self.emojis),
            CombatAutopsyLayout(ev, self.players, self.emojis),
            CombatLootLayout(ev, {"top_loot": []}, "loot.png", self.emojis),
            BattleLayoutView(rep, self.players, diag_b, "battle.png", self.emojis),
            BattleLeadersLayout(rep, self.players, self.emojis),
            BattleGuildsLayout(rep, self.emojis),
            BattleFileLayout(rep, "report.md", self.emojis),
            DossierLayoutView(p1, dp1, "dossier.png", self.emojis),
            DuelLayoutView(p1, p2, dd, "duel.png", self.emojis),
            BattleBrowserLayoutView(bot_stub, [rep]),
            CombatHistoryBrowserView(bot_stub, "p1", [ev], 0, diag_c, "hist.png"),
            CommandCenterLayoutView(bot_stub, 42, gold_price=9935),
        ]
        for view in views_to_verify:
            with self.subTest(view=type(view).__name__):
                self.assertTrue(view.has_components_v2())
                self.assertLessEqual(view.total_children_count, 40)
                serialized = view.to_components()
                self.assertTrue(isinstance(serialized, list) and len(serialized) >= 1)

        # Discord 2.7 Modal V2
        modal = BotmehConfigModal(bot_stub, 42)
        modal_dict = modal.to_dict()
        self.assertEqual(len(modal_dict["components"]), 5)

        # Discord Poll
        poll = build_tribunal_poll(diag_c.poll_question, diag_c.poll_options)
        self.assertGreaterEqual(len(poll.answers), 4)

        # Persistent DynamicItems templates (all 15 interactive controls are statelessly persistent)
        self.assertEqual(len(PERSISTENT_DYNAMIC_ITEMS), 15)
        for view in (
            CombatLayoutView(ev, diag_c, "kill.png", self.emojis),
            BattleLayoutView(rep, self.players, diag_b, "battle.png", self.emojis),
            BattleBrowserLayoutView(bot_stub, [rep]),
            CombatHistoryBrowserView(bot_stub, "p1", [ev], 0, diag_c, "hist.png"),
            CommandCenterLayoutView(bot_stub, 42, gold_price=9935),
        ):
            self.assertTrue(view.is_persistent(), f"{type(view).__name__} debe ser 100% persistente")

        # GuildConfig & Poll storage persistence
        cfg = GuildConfig(roast_level="despiadado", enable_silver=False, spoiler_humiliation=True)
        self.store.set_guild_config(42, cfg)
        loaded = self.store.get_guild_config(42)
        self.assertEqual(loaded, cfg)
        self.store.record_poll(42, "combat", 9001, 555001, datetime.now(timezone.utc))
        self.assertEqual(self.store.get_poll_message_id(42, "combat", 9001), 555001)


class Python310TimeoutAndDiskCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_asyncio_timeout_error_is_caught_and_retried_and_icons_degrade_gracefully(self):
        import asyncio as aio

        calls = 0

        class FakeResponse:
            status = 200
            url = SimpleNamespace(path="/test")

            async def __aenter__(self):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise aio.TimeoutError()
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, content_type=None):
                return [{"ok": True}]

            async def read(self):
                raise aio.TimeoutError()

        fake_session = SimpleNamespace(get=lambda *a, **kw: FakeResponse())
        with tempfile.TemporaryDirectory() as td:
            client = AlbionClient(fake_session, icon_cache_dir=Path(td) / "icons")
            res = await client._get("https://gameinfo.albiononline.com/api/gameinfo/test")
            self.assertEqual(res, [{"ok": True}])
            self.assertEqual(calls, 2)

            # Icon timeout never raises — returns None so combat cards still publish
            icon = await client.item_icon("T6_2H_LONGBOW@1", 2)
            self.assertIsNone(icon)

            # Disk cache hit works without network
            sample_png = build_application_emoji_assets(BACKGROUND)["botmeh_fame"]
            disk_file = client._icon_disk_path("T8_BAG", 1)
            disk_file.write_bytes(sample_png)
            client.session = None
            cached = await client.item_icon("T8_BAG", 1)
            self.assertEqual(cached, sample_png)

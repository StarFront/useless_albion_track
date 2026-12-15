from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import TYPE_CHECKING

import discord
from discord import ui

from albion import AlbionError, AlbionNotFound, combat_time, parse_time
from embeds import (
    ANSI_CYAN,
    ANSI_GRAY,
    ANSI_GREEN,
    ANSI_RED,
    ANSI_RESET,
    ANSI_YELLOW,
    battle_ansi_squad,
    battle_url,
    build_battle_dossier_markdown,
    combat_ansi_telemetry,
    format_battle_guilds_ansi,
    format_gear_autopsy,
    format_participants_ansi,
    kill_url,
    player_url,
)
from items_catalog import format_item_compact, kill_area_label, parse_item_type
from satire import (
    BattleDiagnosis,
    CombatDiagnosis,
    DuelDiagnosis,
    ProfileDiagnosis,
    compute_squad_awards,
    diagnose_battle,
    diagnose_combat,
    diagnose_duel,
    diagnose_profile,
    fmt_compact,
    fmt_int,
)
from storage import GuildConfig
from tracking import BATTLE_HISTORY

if TYPE_CHECKING:
    from bot import Botmeh


logger = logging.getLogger(__name__)
POLL_EMOJIS = ("🤨", "💀", "🐀", "🤡", "💸")


def _clip(text: str, limit: int = 3800) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _accent(hex_color: str) -> discord.Color:
    return discord.Color.from_str(hex_color)


def build_tribunal_poll(question: str, options: tuple[str, ...], *, hours: int = 24) -> discord.Poll:
    poll = discord.Poll(question=question[:300], duration=timedelta(hours=max(1, min(168, hours))))
    for idx, opt in enumerate(options[:10]):
        poll.add_answer(text=opt[:55], emoji=POLL_EMOJIS[idx % len(POLL_EMOJIS)])
    return poll


# =============================================================================
# DISCORD 2.7 MODAL V2 (Label + RadioGroup + CheckboxGroup + ChannelSelect)
# =============================================================================

class BotmehConfigModal(ui.Modal, title="Configuración Satírica de Botmeh"):
    def __init__(self, bot: Botmeh, guild_id: int):
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        current = bot.store.get_guild_config(guild_id)

        self.add_item(
            ui.TextDisplay(
                "Personaliza el calibre del sarcasmo, los módulos forenses y los canales automáticos del servidor."
            )
        )

        self.roast_radio = ui.RadioGroup(
            custom_id="bm_roast_level",
            required=True,
            options=[
                discord.RadioGroupOption(
                    label="Diplomático (Suave)",
                    value="suave",
                    description="Elegante, civilizado y con ironía sutil.",
                    default=current.roast_level == "suave",
                ),
                discord.RadioGroupOption(
                    label="Ácido (Clásico del Gato)",
                    value="acido",
                    description="Sátira punzante con veredictos memorables.",
                    default=current.roast_level == "acido",
                ),
                discord.RadioGroupOption(
                    label="Despiadado (Sin Piedad)",
                    value="despiadado",
                    description="Autopsias brutales para cada error y donación.",
                    default=current.roast_level == "despiadado",
                ),
            ],
        )
        self.add_item(
            ui.Label(
                text="Calibre del sarcasmo",
                description="Define la personalidad de las crónicas y veredictos.",
                component=self.roast_radio,
            )
        )

        self.modules_group = ui.CheckboxGroup(
            custom_id="bm_modules",
            required=False,
            min_values=0,
            max_values=5,
            options=[
                discord.CheckboxGroupOption(
                    label="Valorización en Silver y Oro (AODP)",
                    value="silver",
                    description="Calcula el valor en silver del set y mochila en cada combate.",
                    default=current.enable_silver,
                ),
                discord.CheckboxGroupOption(
                    label="Tribunal del Gato (Encuestas nativas)",
                    value="polls",
                    description="Habilita el botón para lanzar juicios interactivos en el canal.",
                    default=current.enable_polls,
                ),
                discord.CheckboxGroupOption(
                    label="Detector de Rachas y Tilt",
                    value="streaks",
                    description="Avisa cuando alguien encadena 3+ kills o 3+ muertes seguidas.",
                    default=current.enable_streaks,
                ),
                discord.CheckboxGroupOption(
                    label="Detector de Turistas ZvZ (0/0/0)",
                    value="tourist",
                    description="Destaca cuando un seguido va a una ZvZ con 0 daño y 0 curación.",
                    default=current.enable_tourist_alert,
                ),
                discord.CheckboxGroupOption(
                    label="Spoiler en muertes traumáticas",
                    value="spoiler",
                    description="Oculta tras spoiler las tarjetas con humillación ≥ 70/100.",
                    default=current.spoiler_humiliation,
                ),
            ],
        )
        self.add_item(
            ui.Label(
                text="Módulos forenses activos",
                description="Activa o desactiva módulos en tiempo real.",
                component=self.modules_group,
            )
        )

        combat_defaults = []
        battle_defaults = []
        existing_combat = bot.store.channel_id(guild_id, "combat")
        existing_battle = bot.store.channel_id(guild_id, "battle")
        if existing_combat:
            combat_defaults.append(discord.Object(id=existing_combat))
        if existing_battle:
            battle_defaults.append(discord.Object(id=existing_battle))

        self.combat_channel_select = ui.ChannelSelect(
            custom_id="bm_combat_ch",
            channel_types=[discord.ChannelType.text],
            placeholder="Mantener canal actual de killbot...",
            min_values=1,
            max_values=1,
            required=False,
            default_values=combat_defaults,
        )
        self.add_item(
            ui.Label(
                text="Canal del Killbot",
                description="Opcional: cambia dónde caen las kills y muertes.",
                component=self.combat_channel_select,
            )
        )

        self.battle_channel_select = ui.ChannelSelect(
            custom_id="bm_battle_ch",
            channel_types=[discord.ChannelType.text],
            placeholder="Mantener canal actual de batallas...",
            min_values=1,
            max_values=1,
            required=False,
            default_values=battle_defaults,
        )
        self.add_item(
            ui.Label(
                text="Canal de Batallas ZvZ",
                description="Opcional: cambia dónde se publican los reportes de batallas.",
                component=self.battle_channel_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        selected_mods = set(self.modules_group.values)
        new_cfg = GuildConfig(
            roast_level=self.roast_radio.value or "acido",
            enable_silver="silver" in selected_mods,
            enable_polls="polls" in selected_mods,
            enable_streaks="streaks" in selected_mods,
            enable_tourist_alert="tourist" in selected_mods,
            spoiler_humiliation="spoiler" in selected_mods,
        )
        self.bot.store.set_guild_config(self.guild_id, new_cfg)

        channel_note = ""
        combat_id = self.combat_channel_select.values[0].id if self.combat_channel_select.values else self.bot.store.channel_id(self.guild_id, "combat")
        battle_id = self.battle_channel_select.values[0].id if self.battle_channel_select.values else self.bot.store.channel_id(self.guild_id, "battle")
        if combat_id and battle_id:
            self.bot.store.set_channels(self.guild_id, combat_id, battle_id, datetime.now(timezone.utc))
            channel_note = f"\n📡 **Canales:** Killbot <#{combat_id}> · Batallas <#{battle_id}>"

        mods_txt = ", ".join(
            label
            for flag, label in (
                (new_cfg.enable_silver, "Silver AODP"),
                (new_cfg.enable_polls, "Tribunal"),
                (new_cfg.enable_streaks, "Rachas/Tilt"),
                (new_cfg.enable_tourist_alert, "Turistas 0/0/0"),
                (new_cfg.spoiler_humiliation, "Spoiler Trauma"),
            )
            if flag
        ) or "Ninguno"

        view = SimpleNoticeLayout(
            title=f"{self.bot.emoji_bank.gato} Configuración de Botmeh actualizada",
            body=(
                f"**Calibre satírico:** `{new_cfg.roast_level}`\n"
                f"**Módulos activos:** {mods_txt}"
                f"{channel_note}"
            ),
            accent="#34d399",
        )
        await interaction.response.send_message(view=view, ephemeral=True)


# =============================================================================
# STATELESS PERSISTENT DYNAMIC ITEMS (Survive Bot Restarts Forever!)
# =============================================================================

class CombatAutopsyButton(ui.DynamicItem[ui.Button], template=r"bm:ca:(?P<event_id>\d+)"):
    def __init__(self, event_id: int):
        super().__init__(
            ui.Button(
                label="Autopsia",
                emoji="🔍",
                style=discord.ButtonStyle.primary,
                custom_id=f"bm:ca:{event_id}",
            )
        )
        self.event_id = event_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> CombatAutopsyButton:
        return cls(int(match["event_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        event = await bot.tracking.get_combat_event(self.event_id)
        if not event:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Expediente extraviado", "Albion no devolvió datos para este combate.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        cfg = bot.store.get_guild_config(interaction.guild_id)
        event = await bot.tracking.enrich_combat(event, enable_silver=cfg.enable_silver)
        view = CombatAutopsyLayout(event, bot.settings.players, bot.emoji_bank)
        await interaction.followup.send(view=view, ephemeral=True)


class CombatLootButton(ui.DynamicItem[ui.Button], template=r"bm:cl:(?P<event_id>\d+)"):
    def __init__(self, event_id: int, count_items: int | None = None):
        label = f"Botín ({count_items})" if count_items else "Botín"
        super().__init__(
            ui.Button(
                label=label,
                emoji="🎒",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:cl:{event_id}",
            )
        )
        self.event_id = event_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> CombatLootButton:
        return cls(int(match["event_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        event = await bot.tracking.get_combat_event(self.event_id)
        if not event:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Mochila no encontrada", "No se pudo recuperar el inventario de este evento.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        event = await bot.tracking.enrich_combat(event, enable_silver=True)
        valuation = event.get("Valuation") or {}
        png = await bot.cards.build_loot(event, valuation)
        filename = f"botin-{self.event_id}.png"
        view = CombatLootLayout(event, valuation, filename, bot.emoji_bank)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()


class CombatRivalButton(ui.DynamicItem[ui.Button], template=r"bm:cr:(?P<event_id>\d+)"):
    def __init__(self, event_id: int):
        super().__init__(
            ui.Button(
                label="Rival",
                emoji="🕵️",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:cr:{event_id}",
            )
        )
        self.event_id = event_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> CombatRivalButton:
        return cls(int(match["event_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        event = await bot.tracking.get_combat_event(self.event_id)
        if not event:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Sin datos del rival", "No se pudo recuperar el evento.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        killer = event.get("Killer") or {}
        victim = event.get("Victim") or {}
        target = victim if killer.get("Id") in bot.settings.players and victim.get("Id") not in bot.settings.players else killer
        target_id = target.get("Id")
        if not target_id:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Identidad oculta", "Albion no incluyó ID de personaje para este rival.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        try:
            profile = await bot.albion.player_profile(target_id)
        except AlbionError:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Gameinfo sin respuesta", "No se pudo consultar el expediente del rival ahora.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        cfg = bot.store.get_guild_config(interaction.guild_id)
        diag = diagnose_profile(profile, roast_level=cfg.roast_level)
        weapon = ((target.get("Equipment") or {}).get("MainHand") or {}).get("Type")
        png = await bot.cards.build_dossier(profile, diag, recent_weapons=[weapon] if weapon else [])
        filename = f"rival-{target_id}.png"
        view = DossierLayoutView(profile, diag, filename, bot.emoji_bank, subtitle="INTELIGENCIA DE RIVAL EN VIVO")
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()


class CombatPollButton(ui.DynamicItem[ui.Button], template=r"bm:cp:(?P<event_id>\d+)"):
    def __init__(self, event_id: int):
        super().__init__(
            ui.Button(
                label="Tribunal",
                emoji="⚖️",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:cp:{event_id}",
            )
        )
        self.event_id = event_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> CombatPollButton:
        return cls(int(match["event_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        guild_id = interaction.guild_id or 0
        cfg = bot.store.get_guild_config(guild_id)
        if not cfg.enable_polls:
            await interaction.response.send_message(
                view=SimpleNoticeLayout("Tribunal desactivado", "Un administrador desactivó las encuestas en `/configurar panel`.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        existing_msg = bot.store.get_poll_message_id(guild_id, "combat", self.event_id)
        if existing_msg:
            await interaction.response.send_message(
                view=SimpleNoticeLayout(
                    "Juicio ya abierto",
                    f"Ya existe un Tribunal abierto para el evento **#{self.event_id}**.",
                    accent="#fbbf24",
                ),
                ephemeral=True,
            )
            return
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Solo puedo abrir un Tribunal dentro de un canal de texto.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        event = await bot.tracking.get_combat_event(self.event_id)
        if not event:
            await interaction.followup.send("No encontré los datos del evento para abrir juicio.", ephemeral=True)
            return
        diag = diagnose_combat(event, bot.settings.players, roast_level=cfg.roast_level)
        poll = build_tribunal_poll(diag.poll_question, diag.poll_options, hours=24)
        try:
            msg = await interaction.channel.send(poll=poll)
            bot.store.record_poll(guild_id, "combat", self.event_id, msg.id, datetime.now(timezone.utc))
            await interaction.followup.send(
                view=SimpleNoticeLayout(
                    f"{bot.emoji_bank.gato} Tribunal convocado",
                    f"La encuesta satírica del evento **#{self.event_id}** ya está abierta en el canal.",
                    accent="#34d399",
                ),
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(f"No tengo permiso para publicar encuestas aquí ({exc.status}).", ephemeral=True)


class BattleLeadersButton(ui.DynamicItem[ui.Button], template=r"bm:bl:(?P<battle_id>\d+)"):
    def __init__(self, battle_id: int):
        super().__init__(
            ui.Button(
                label="MVPs y Bajas",
                emoji="⚔️",
                style=discord.ButtonStyle.primary,
                custom_id=f"bm:bl:{battle_id}",
            )
        )
        self.battle_id = battle_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> BattleLeadersButton:
        return cls(int(match["battle_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = await bot.tracking.get_battle_report(self.battle_id)
        except AlbionError:
            await interaction.followup.send("No pude consultar esta batalla ahora.", ephemeral=True)
            return
        view = BattleLeadersLayout(report, bot.settings.players, bot.emoji_bank)
        await interaction.followup.send(view=view, ephemeral=True)


class BattleGuildsButton(ui.DynamicItem[ui.Button], template=r"bm:bg:(?P<battle_id>\d+)"):
    def __init__(self, battle_id: int):
        super().__init__(
            ui.Button(
                label="Gremios",
                emoji="🏰",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:bg:{battle_id}",
            )
        )
        self.battle_id = battle_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> BattleGuildsButton:
        return cls(int(match["battle_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = await bot.tracking.get_battle_report(self.battle_id)
        except AlbionError:
            await interaction.followup.send("No pude consultar esta batalla ahora.", ephemeral=True)
            return
        view = BattleGuildsLayout(report, bot.emoji_bank)
        await interaction.followup.send(view=view, ephemeral=True)


class BattleFileButton(ui.DynamicItem[ui.Button], template=r"bm:bf:(?P<battle_id>\d+)"):
    def __init__(self, battle_id: int):
        super().__init__(
            ui.Button(
                label="Expediente",
                emoji="📎",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:bf:{battle_id}",
            )
        )
        self.battle_id = battle_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> BattleFileButton:
        return cls(int(match["battle_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = await bot.tracking.get_battle_report(self.battle_id)
        except AlbionError:
            await interaction.followup.send("No pude generar el expediente de esta batalla.", ephemeral=True)
            return
        cfg = bot.store.get_guild_config(interaction.guild_id)
        diag = diagnose_battle(report, bot.settings.players, roast_level=cfg.roast_level, enable_tourist_alert=cfg.enable_tourist_alert)
        md_bytes = build_battle_dossier_markdown(report, bot.settings.players, diag)
        filename = f"expediente-batalla-{self.battle_id}.md"
        view = BattleFileLayout(report, filename, bot.emoji_bank)
        file = discord.File(BytesIO(md_bytes), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()


class BattlePollButton(ui.DynamicItem[ui.Button], template=r"bm:bp:(?P<battle_id>\d+)"):
    def __init__(self, battle_id: int):
        super().__init__(
            ui.Button(
                label="Juicio ZvZ",
                emoji="⚖️",
                style=discord.ButtonStyle.secondary,
                custom_id=f"bm:bp:{battle_id}",
            )
        )
        self.battle_id = battle_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> BattlePollButton:
        return cls(int(match["battle_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        guild_id = interaction.guild_id or 0
        cfg = bot.store.get_guild_config(guild_id)
        if not cfg.enable_polls:
            await interaction.response.send_message(
                view=SimpleNoticeLayout("Tribunal desactivado", "Las encuestas están desactivadas en `/configurar panel`.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        if bot.store.get_poll_message_id(guild_id, "battle", self.battle_id):
            await interaction.response.send_message(
                view=SimpleNoticeLayout("Juicio ya abierto", f"Ya existe una encuesta para la batalla **#{self.battle_id}**.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Solo puedo publicar encuestas en canales de texto.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            report = await bot.tracking.get_battle_report(self.battle_id)
        except AlbionError:
            await interaction.followup.send("No pude cargar la batalla para abrir el juicio.", ephemeral=True)
            return
        diag = diagnose_battle(report, bot.settings.players, roast_level=cfg.roast_level)
        poll = build_tribunal_poll(diag.poll_question, diag.poll_options, hours=24)
        try:
            msg = await interaction.channel.send(poll=poll)
            bot.store.record_poll(guild_id, "battle", self.battle_id, msg.id, datetime.now(timezone.utc))
            await interaction.followup.send(
                view=SimpleNoticeLayout(f"{bot.emoji_bank.gato} Juicio ZvZ publicado", f"Encuesta abierta para la batalla **#{self.battle_id}**.", accent="#34d399"),
                ephemeral=True,
            )
        except discord.HTTPException as exc:
            await interaction.followup.send(f"No tengo permiso para publicar encuestas aquí ({exc.status}).", ephemeral=True)


class OpenConfigModalButton(ui.DynamicItem[ui.Button], template=r"bm:cfg"):
    def __init__(self):
        super().__init__(
            ui.Button(
                label="Configurar Botmeh",
                emoji="⚙️",
                style=discord.ButtonStyle.secondary,
                custom_id="bm:cfg",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: ui.Button, match) -> OpenConfigModalButton:
        return cls()

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Este panel solo funciona dentro de un servidor.", ephemeral=True)
            return
        perms = interaction.permissions
        if not perms.manage_guild:
            await interaction.response.send_message(
                "Necesitas el permiso **Gestionar servidor** para abrir la configuración.", ephemeral=True
            )
            return
        bot: Botmeh = interaction.client  # type: ignore[assignment]
        await interaction.response.send_modal(BotmehConfigModal(bot, interaction.guild_id))


PERSISTENT_DYNAMIC_ITEMS = (
    CombatAutopsyButton,
    CombatLootButton,
    CombatRivalButton,
    CombatPollButton,
    BattleLeadersButton,
    BattleGuildsButton,
    BattleFileButton,
    BattlePollButton,
    OpenConfigModalButton,
)


# =============================================================================
# COMPONENTS V2 LAYOUT VIEWS
# =============================================================================

class SimpleNoticeLayout(ui.LayoutView):
    def __init__(self, title: str, body: str, *, accent: str = "#7fb4f7", footer: str | None = None):
        super().__init__(timeout=None)
        parts = [ui.TextDisplay(_clip(f"### {title}\n{body}"))]
        if footer:
            parts.append(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            parts.append(ui.TextDisplay(f"-# {footer}"))
        self.add_item(ui.Container(*parts, accent_colour=_accent(accent)))


class CombatLayoutView(ui.LayoutView):
    def __init__(
        self,
        event: dict,
        diag: CombatDiagnosis,
        filename: str,
        emoji_bank,
        *,
        include_poll: bool = True,
    ):
        super().__init__(timeout=None)
        event_id = int(event["EventId"])
        killer = discord.utils.escape_markdown((event.get("Killer") or {}).get("Name") or "Desconocido")
        victim = discord.utils.escape_markdown((event.get("Victim") or {}).get("Name") or "Desconocido")
        ts = discord.utils.format_dt(combat_time(event), "R")
        tags_line = " · ".join(f"`{t}`" for t in diag.tags)
        badge_emoji = emoji_bank.death if diag.outcome == "death" else emoji_bank.gato if diag.outcome == "betrayal" else emoji_bank.kill

        inv_count = len((event.get("Victim") or {}).get("Inventory") or [])
        buttons: list[ui.Item] = [
            CombatAutopsyButton(event_id),
            CombatLootButton(event_id, inv_count if inv_count else None),
            CombatRivalButton(event_id),
        ]
        if include_poll:
            buttons.append(CombatPollButton(event_id))
        buttons.append(ui.Button(label="Killboard", style=discord.ButtonStyle.link, url=kill_url(event_id)))

        header = (
            f"## {badge_emoji} {diag.headline}\n"
            f"{tags_line} · {ts}"
        )
        body = (
            f"{emoji_bank.gato} {diag.chronicle}\n"
            f"{combat_ansi_telemetry(event, diag)}\n"
            f"-# Albion Américas · Evento #{event_id} · {killer} → {victim}"
        )
        container = ui.Container(
            ui.TextDisplay(_clip(header)),
            ui.MediaGallery(
                discord.MediaGalleryItem(
                    media=f"attachment://{filename}",
                    description=f"{diag.title}: {killer} contra {victim} — {diag.card_quote}",
                    spoiler=diag.should_spoiler,
                )
            ),
            ui.TextDisplay(_clip(body)),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.ActionRow(*buttons),
            accent_colour=_accent(diag.accent_hex),
        )
        self.add_item(container)


class CombatAutopsyLayout(ui.LayoutView):
    def __init__(self, event: dict, players: dict[str, str], emoji_bank):
        super().__init__(timeout=None)
        event_id = int(event["EventId"])
        killer = event.get("Killer") or {}
        victim = event.get("Victim") or {}
        val = event.get("Valuation") or {}
        prices = val.get("item_prices") or {}

        k_silver = f" · **~{fmt_compact(val['killer_gear'])}** silver" if val.get("killer_gear") else ""
        v_silver = f" · **~{fmt_compact(val['victim_gear'])}** silver" if val.get("victim_gear") else ""
        bag_silver = f" · Mochila **~{fmt_compact(val['victim_bag'])}** silver" if val.get("victim_bag") else ""

        header = (
            f"## 🔍 Autopsia Forense · Evento #{event_id}\n"
            f"-# {kill_area_label(event.get('KillArea'))} · Fama PvP: **{fmt_int(int(event.get('TotalVictimKillFame') or 0))}**"
            + (f" · Pérdida total víctima: **~{fmt_compact(val['total_victim_loss'])}** silver" if val.get("total_victim_loss") else "")
            + (f" (≈ **{val['gold_equiv']}** oro)" if val.get("gold_equiv") else "")
        )
        killer_block = (
            f"### {emoji_bank.kill} Asesino: {discord.utils.escape_markdown(killer.get('Name', '?'))} (IP {killer.get('AverageItemPower') or '?'}{k_silver})\n"
            + format_gear_autopsy(killer, prices)
        )
        victim_block = (
            f"### {emoji_bank.death} Víctima: {discord.utils.escape_markdown(victim.get('Name', '?'))} (IP {victim.get('AverageItemPower') or '?'}{v_silver}{bag_silver})\n"
            + format_gear_autopsy(victim, prices)
        )
        part_block = f"### ⚔️ Desglose de Participantes\n{format_participants_ansi(event)}"

        container = ui.Container(
            ui.TextDisplay(_clip(header)),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(_clip(killer_block, 1400)),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(_clip(victim_block, 1400)),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(_clip(part_block, 1100)),
            ui.ActionRow(
                CombatLootButton(event_id, len(victim.get("Inventory") or []) or None),
                CombatRivalButton(event_id),
                ui.Button(label="Killboard Oficial", style=discord.ButtonStyle.link, url=kill_url(event_id)),
            ),
            accent_colour=_accent("#38bdf8"),
        )
        self.add_item(container)


class CombatLootLayout(ui.LayoutView):
    def __init__(self, event: dict, valuation: dict, filename: str, emoji_bank):
        super().__init__(timeout=None)
        victim_name = discord.utils.escape_markdown((event.get("Victim") or {}).get("Name") or "Víctima")
        top_loot = (valuation.get("top_loot") or [])[:8]
        lines = []
        for item in top_loot:
            label = format_item_compact(item["Type"], item.get("Quality"), item.get("Count", 1))
            val = int(item.get("total_silver") or 0)
            lines.append(f"• {label}" + (f" — **~{fmt_compact(val)}** silver" if val else ""))
        summary = "\n".join(lines) if lines else "_La mochila estaba vacía como promesa de político._"

        container = ui.Container(
            ui.TextDisplay(
                _clip(
                    f"## 🎒 Botín de Mochila · {victim_name}\n"
                    f"{emoji_bank.silver} Mochila: **~{fmt_compact(valuation.get('victim_bag') or 0)}** · "
                    f"Set: **~{fmt_compact(valuation.get('victim_gear') or 0)}** · "
                    f"Total: **~{fmt_compact(valuation.get('total_victim_loss') or 0)}** silver"
                )
            ),
            ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}", description=f"Botín de {victim_name}")),
            ui.TextDisplay(_clip(f"### Top objetos saqueados\n{summary}")),
            accent_colour=_accent("#fbbf24"),
        )
        self.add_item(container)


class BattleLayoutView(ui.LayoutView):
    def __init__(
        self,
        report: dict,
        players: dict[str, str],
        diag: BattleDiagnosis,
        filename: str,
        emoji_bank,
        *,
        include_poll: bool = True,
    ):
        super().__init__(timeout=None)
        battle_id = int(report["id"])
        started = parse_time(report["start"])
        ended = parse_time(report["end"])
        dur_s = max(0, int((ended - started).total_seconds()))
        mins, secs = divmod(dur_s, 60)

        loc = f" · {discord.utils.escape_markdown(report['location'])}" if report.get("location") else ""
        status_note = ""
        if report.get("status") not in (None, "complete"):
            status_note = "\n-# Reporte parcial de Albion Battles."
        elif report.get("timeout") and parse_time(report["timeout"]) > datetime.now(timezone.utc):
            status_note = "\n-# Batalla en curso según Gameinfo."

        header = (
            f"## ⚔️ {diag.headline}\n"
            f"`{diag.stamp}` · **{report['total_players']}** jugadores · **{report['total_kills']}** bajas · "
            f"**{fmt_compact(report['total_fame'])}** fama · **{mins}m {secs:02d}s**{loc} · {discord.utils.format_dt(started, 'R')}"
        )
        body = (
            f"{emoji_bank.gato} {diag.chronicle}\n"
            f"{battle_ansi_squad(report, players, diag)}"
            f"{status_note}\n"
            f"-# Américas · {'Albion Battles' if report.get('indexed') else 'Gameinfo'} · Batalla #{battle_id}"
        )

        buttons: list[ui.Item] = [
            BattleLeadersButton(battle_id),
            BattleGuildsButton(battle_id),
            BattleFileButton(battle_id),
        ]
        if include_poll:
            buttons.append(BattlePollButton(battle_id))
        buttons.append(ui.Button(label="Ver Web", style=discord.ButtonStyle.link, url=battle_url(report)))

        container = ui.Container(
            ui.TextDisplay(_clip(header)),
            ui.MediaGallery(
                discord.MediaGalleryItem(
                    media=f"attachment://{filename}",
                    description=f"Sala de Guerra Batalla #{battle_id}: {diag.card_quote}",
                )
            ),
            ui.TextDisplay(_clip(body)),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.ActionRow(*buttons),
            accent_colour=_accent(diag.accent_hex),
        )
        self.add_item(container)


class BattleLeadersLayout(ui.LayoutView):
    def __init__(self, report: dict, players: dict[str, str], emoji_bank):
        super().__init__(timeout=None)
        leaders = report.get("leaders") or {}
        lead_lines = []
        labels = (
            ("damage", "💥 Mayor Daño"),
            ("healing", "🩺 Mayor Curación"),
            ("kills", "⚔️ Más Kills"),
            ("assists", "🤝 Más Asistencias"),
            ("most_expensive_death", "💸 Muerte Más Cara"),
        )
        for key, label in labels:
            row = leaders.get(key)
            if not row:
                continue
            g = f" ({row['guild']})" if row.get("guild") else ""
            w = f" · {parse_item_type(row['weapon']).short_name}" if row.get("weapon") else ""
            lead_lines.append(f"• **{label}:** {discord.utils.escape_markdown(row['name'])}{g} — **{fmt_int(row['value'])}**{w}")

        highlights = report.get("highlights") or []
        hl_lines = []
        for h in highlights[:10]:
            mark = "🟢" if h.get("killer_id") in players else "🔴"
            hl_lines.append(
                f"{mark} **{discord.utils.escape_markdown(h['killer'])}** → **{discord.utils.escape_markdown(h['victim'])}** "
                f"(`{fmt_compact(h['fame'])}` fama)"
            )

        container = ui.Container(
            ui.TextDisplay(f"## {emoji_bank.gato} Líderes y Cronología · Batalla #{report['id']}"),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(_clip("### 🏆 Cuadro de Honor\n" + ("\n".join(lead_lines) or "_Sin líderes indexados._"))),
            ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(_clip("### 📜 Bajas con Participación del Escuadrón\n" + ("\n".join(hl_lines) or "_Sin bajas individuales registradas para el escuadrón._"))),
            accent_colour=_accent("#38bdf8"),
        )
        self.add_item(container)


class BattleGuildsLayout(ui.LayoutView):
    def __init__(self, report: dict, emoji_bank):
        super().__init__(timeout=None)
        alliances = report.get("alliances") or []
        ally_txt = ""
        if alliances:
            ally_lines = [
                f"• **[{discord.utils.escape_markdown(a['name'])}]** — {a['players']} jugadores · {a['kills']}K / {a['deaths']}D · {fmt_compact(a['fame'])} fama"
                for a in alliances[:6]
            ]
            ally_txt = "### 🛡️ Alianzas\n" + "\n".join(ally_lines)

        items: list[ui.Item] = [
            ui.TextDisplay(f"## 🏰 Gremios y Alianzas · Batalla #{report['id']}"),
            ui.TextDisplay(_clip(format_battle_guilds_ansi(report))),
        ]
        if ally_txt:
            items.append(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            items.append(ui.TextDisplay(_clip(ally_txt)))
        self.add_item(ui.Container(*items, accent_colour=_accent("#fbbf24")))


class BattleFileLayout(ui.LayoutView):
    def __init__(self, report: dict, filename: str, emoji_bank):
        super().__init__(timeout=None)
        self.add_item(
            ui.Container(
                ui.TextDisplay(
                    f"## 📎 Expediente Forense · Batalla #{report['id']}\n"
                    f"{emoji_bank.gato} Informe completo listo para descargar y archivar como evidencia."
                ),
                ui.File(f"attachment://{filename}"),
                accent_colour=_accent("#7fb4f7"),
            )
        )


class DossierLayoutView(ui.LayoutView):
    def __init__(
        self,
        profile: dict,
        diag: ProfileDiagnosis,
        filename: str,
        emoji_bank,
        *,
        subtitle: str = "EXPEDIENTE FORENSE DE JUGADOR",
    ):
        super().__init__(timeout=None)
        guild = profile.get("guild") or "Sin gremio"
        ally = f"[{profile['alliance']}] " if profile.get("alliance") else ""
        badges_str = " · ".join(f"`{b}`" for b in diag.badges)

        pve_b = profile.get("pve_breakdown") or {}
        top_zone = max(pve_b.items(), key=lambda kv: kv[1])[0] if any(pve_b.values()) else "Ninguna"
        ansi = (
            "```ansi\n"
            f"{ANSI_GREEN}KILL FAME {ANSI_RESET} {fmt_int(profile['kill_fame']):>15}   "
            f"{ANSI_RED}DEATH FAME{ANSI_RESET} {fmt_int(profile['death_fame']):>15}\n"
            f"{ANSI_CYAN}PvE TOTAL {ANSI_RESET} {fmt_int(profile['pve_total']):>15}   "
            f"{ANSI_YELLOW}CRAFTING  {ANSI_RESET} {fmt_int(profile['crafting_total']):>15}\n"
            f"{ANSI_GRAY}GATHERING {ANSI_RESET} {fmt_int(profile['gathering_total']):>15}   "
            f"{ANSI_GRAY}ZONA TOP  {ANSI_RESET} {top_zone:>15}\n"
            "```"
        )

        actions = []
        if profile.get("id"):
            actions.append(ui.Button(label="Killboard Oficial", style=discord.ButtonStyle.link, url=player_url(profile["id"])))

        children: list[ui.Item] = [
            ui.TextDisplay(
                _clip(
                    f"-# {subtitle}\n"
                    f"## {emoji_bank.gato} {discord.utils.escape_markdown(profile['name'])} · {ally}{discord.utils.escape_markdown(guild)}\n"
                    f"**Arquetipo:** `{diag.archetype}` · {badges_str}"
                )
            ),
            ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}", description=f"Expediente de {profile['name']}")),
            ui.TextDisplay(_clip(f"{diag.roast}\n{ansi}")),
        ]
        if actions:
            children.append(ui.ActionRow(*actions))
        self.add_item(ui.Container(*children, accent_colour=_accent(diag.accent_hex)))


class DuelLayoutView(ui.LayoutView):
    def __init__(self, left_profile: dict, right_profile: dict, diag: DuelDiagnosis, filename: str, emoji_bank):
        super().__init__(timeout=None)
        accent = "#38bdf8" if diag.winner_name == left_profile["name"] else "#fbbf24" if diag.winner_name == right_profile["name"] else "#c084fc"
        self.add_item(
            ui.Container(
                ui.TextDisplay(
                    f"## ⚔️ Duelo del Tribunal · {discord.utils.escape_markdown(left_profile['name'])} vs {discord.utils.escape_markdown(right_profile['name'])}\n"
                    f"`Marcador {diag.score_left} — {diag.score_right}`"
                ),
                ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}", description="Comparativa Cara a Cara")),
                ui.TextDisplay(_clip(f"{emoji_bank.gato} {diag.verdict}")),
                accent_colour=_accent(accent),
            )
        )


# =============================================================================
# INTERACTIVE MULTI-TAB VIEWS (Hall of Shame, Combat History, Battle Browser, /panel HQ)
# =============================================================================

class SquadBoardLayoutView(ui.LayoutView):
    def __init__(
        self,
        bot: Botmeh,
        *,
        mode: str,
        days: int,
        title: str,
        subtitle: str,
        awards: list[tuple[str, str, str]],
        filename: str,
        accent: str = "#fbbf24",
    ):
        super().__init__(timeout=300)
        self.bot = bot
        self.mode = mode
        self.days = days

        awards_block = "\n".join(f"• **{a}** → **{discord.utils.escape_markdown(w)}** ({m})" for a, w, m in awards) or "_Sin premios todavía._"

        btn_zvz = ui.Button(label=f"ZvZ ({days}d)", emoji="⚔️", style=discord.ButtonStyle.primary if mode == "zvz" else discord.ButtonStyle.secondary)
        btn_career = ui.Button(label="Carrera PvP", emoji="👑", style=discord.ButtonStyle.primary if mode == "career" else discord.ButtonStyle.secondary)
        btn_shame = ui.Button(label="Muro de Vergüenza", emoji="💸", style=discord.ButtonStyle.primary if mode == "shame" else discord.ButtonStyle.secondary)

        btn_zvz.callback = self._make_switcher("zvz")
        btn_career.callback = self._make_switcher("career")
        btn_shame.callback = self._make_switcher("shame")

        self.add_item(
            ui.Container(
                ui.TextDisplay(f"## {bot.emoji_bank.gato} {title}\n-# {subtitle}"),
                ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}", description=title)),
                ui.TextDisplay(_clip(f"### 🏆 Premios y Sentencias Activas\n{awards_block}")),
                ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
                ui.ActionRow(btn_zvz, btn_career, btn_shame),
                accent_colour=_accent(accent),
            )
        )

    def _make_switcher(self, target_mode: str):
        async def _callback(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            view, file = await build_squad_board_response(self.bot, mode=target_mode, days=self.days)
            try:
                await interaction.edit_original_response(view=view, attachments=[file])
            finally:
                file.close()

        return _callback


async def build_squad_board_response(bot: Botmeh, *, mode: str = "career", days: int = 30) -> tuple[SquadBoardLayoutView, discord.File]:
    zvz = bot.tracking.squad_battle_summary(days=days)
    profiles = []
    for pid in bot.settings.players:
        try:
            profiles.append(await bot.albion.player_profile(pid))
        except AlbionError:
            pass
    awards = compute_squad_awards(profiles, zvz)

    if mode == "zvz":
        rows = [
            {
                "name": r["name"],
                "sub": f"{r['guild'] or 'Sin gremio'} · Rol: {r['top_role'] or '—'} · IP {r['avg_ip'] or '—'}",
                "weapon": r["top_weapon"],
                "score": r["battles"] * 100 + r["kills"] * 15 + r["assists"] * 5,
                "bar_color": "#38bdf8",
                "metric_top": f"{r['battles']} batallas · {r['kills']}K / {r['deaths']}D / {r['assists']}A",
                "metric_bottom": (
                    f"Daño {fmt_compact(r['damage'])} · Cura {fmt_compact(r['healing'])}"
                    + (f" · Turista ×{r['tourist_battles']}" if r["tourist_battles"] else "")
                ),
                "badge_color": "#fbbf24" if r["tourist_battles"] else "#34d399",
            }
            for r in zvz
        ]
        title = f"Participación ZvZ · Últimos {days} días"
        subtitle = f"Batallas de {bot.settings.battle_min_players}+ participantes en Albion Américas"
        accent = "#38bdf8"
    elif mode == "shame":
        ordered = sorted(profiles, key=lambda p: (p["death_fame"], -p["fame_ratio"]), reverse=True)
        zvz_map = {r["id"]: r for r in zvz}
        rows = [
            {
                "name": p["name"],
                "sub": f"{p.get('guild') or 'Sin gremio'} · Ratio {p['fame_ratio']:.2f}",
                "weapon": (zvz_map.get(p["id"]) or {}).get("top_weapon"),
                "score": p["death_fame"],
                "bar_color": "#fb7185",
                "metric_top": f"{fmt_compact(p['death_fame'])} Death Fame donada",
                "metric_bottom": (
                    f"Turista ZvZ ×{(zvz_map.get(p['id']) or {}).get('tourist_battles', 0)} · "
                    f"Pesca {fmt_compact(p['fishing_fame'])}"
                ),
                "badge_color": "#fb7185" if p["fame_ratio"] < 1.0 else "#fbbf24",
            }
            for p in ordered
        ]
        title = "Muro de la Vergüenza y Donadores de Silver"
        subtitle = "Ranking oficial de quienes más financian a los enemigos en Albion Américas"
        accent = "#fb7185"
    else:
        ordered = sorted(profiles, key=lambda p: (p["kill_fame"], p["fame_ratio"]), reverse=True)
        zvz_map = {r["id"]: r for r in zvz}
        rows = [
            {
                "name": p["name"],
                "sub": f"{p.get('guild') or 'Sin gremio'}" + (f" [{p['alliance']}]" if p.get("alliance") else ""),
                "weapon": (zvz_map.get(p["id"]) or {}).get("top_weapon"),
                "score": p["kill_fame"],
                "bar_color": "#34d399" if p["fame_ratio"] >= 1.5 else "#fbbf24" if p["fame_ratio"] >= 1.0 else "#fb7185",
                "metric_top": f"{fmt_compact(p['kill_fame'])} KF · Ratio {p['fame_ratio']:.2f}",
                "metric_bottom": f"PvE {fmt_compact(p['pve_total'])} · Craft {fmt_compact(p['crafting_total'])}",
                "badge_color": "#34d399" if p["fame_ratio"] >= 1.5 else "#cbd5e1",
            }
            for p in ordered
        ]
        title = "Salón de la Fama y la Infamia · Botmeh"
        subtitle = "Auditoría integral del escuadrón en Albion Américas"
        accent = "#fbbf24"

    png = await bot.cards.build_squad_board(title, subtitle, rows, awards, accent=accent)
    filename = f"salon-{mode}-{days}d.png"
    view = SquadBoardLayoutView(
        bot,
        mode=mode,
        days=days,
        title=title,
        subtitle=subtitle,
        awards=awards,
        filename=filename,
        accent=accent,
    )
    return view, discord.File(BytesIO(png), filename=filename)


class CombatHistoryBrowserView(ui.LayoutView):
    def __init__(self, bot: Botmeh, player_id: str, events: list[dict], index: int, diag: CombatDiagnosis, filename: str):
        super().__init__(timeout=300)
        self.bot = bot
        self.player_id = player_id
        self.events = events
        self.index = index
        event = events[index]
        event_id = int(event["EventId"])

        prev_btn = ui.Button(label="Anterior", emoji="◀️", style=discord.ButtonStyle.secondary, disabled=index <= 0)
        next_btn = ui.Button(label="Siguiente", emoji="▶️", style=discord.ButtonStyle.secondary, disabled=index >= len(events) - 1)
        prev_btn.callback = self._make_step(index - 1)
        next_btn.callback = self._make_step(index + 1)

        options = []
        for idx, ev in enumerate(events[:15]):
            k = (ev.get("Killer") or {}).get("Name", "?")
            v = (ev.get("Victim") or {}).get("Name", "?")
            kind = "KILL" if (ev.get("Killer") or {}).get("Id") == player_id else "MUERTE"
            options.append(
                discord.SelectOption(
                    label=f"{idx + 1}. [{kind}] {k} → {v}"[:100],
                    value=str(idx),
                    description=f"{fmt_compact(ev.get('TotalVictimKillFame', 0))} fama · #{ev['EventId']}"[:100],
                    default=idx == index,
                )
            )
        picker = ui.Select(placeholder="Saltar a otro combate del historial...", options=options)
        picker.callback = self._on_pick

        header = (
            f"## {bot.emoji_bank.gato} Historial de {bot.settings.players[player_id]} ({index + 1}/{len(events)})\n"
            f"**{diag.headline}** · {discord.utils.format_dt(combat_time(event), 'R')}"
        )
        body = f"{diag.chronicle}\n{combat_ansi_telemetry(event, diag)}"

        self.add_item(
            ui.Container(
                ui.TextDisplay(_clip(header)),
                ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}", description=diag.card_quote)),
                ui.TextDisplay(_clip(body)),
                ui.ActionRow(picker),
                ui.ActionRow(
                    prev_btn,
                    next_btn,
                    CombatAutopsyButton(event_id),
                    CombatLootButton(event_id, len((event.get("Victim") or {}).get("Inventory") or []) or None),
                    ui.Button(label="Killboard", style=discord.ButtonStyle.link, url=kill_url(event_id)),
                ),
                accent_colour=_accent(diag.accent_hex),
            )
        )

    async def _jump(self, interaction: discord.Interaction, new_index: int) -> None:
        await interaction.response.defer()
        cfg = self.bot.store.get_guild_config(interaction.guild_id)
        event = await self.bot.tracking.enrich_combat(self.events[new_index], enable_silver=cfg.enable_silver)
        self.events[new_index] = event
        diag = diagnose_combat(event, self.bot.settings.players, roast_level=cfg.roast_level)
        png = await self.bot.cards.build_combat(event, diag)
        filename = f"hist-{event['EventId']}.png"
        view = CombatHistoryBrowserView(self.bot, self.player_id, self.events, new_index, diag, filename)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.edit_original_response(view=view, attachments=[file])
        finally:
            file.close()

    def _make_step(self, target: int):
        async def _cb(interaction: discord.Interaction) -> None:
            await self._jump(interaction, target)

        return _cb

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        raw = interaction.data.get("values", ["0"])[0] if isinstance(interaction.data, dict) else "0"
        await self._jump(interaction, int(raw))


class BattleBrowserLayoutView(ui.LayoutView):
    def __init__(self, bot: Botmeh, reports: list[dict], *, filter_name: str | None = None):
        super().__init__(timeout=300)
        self.bot = bot
        self.reports = reports[:12]

        lines = []
        options = []
        for report in self.reports:
            date = discord.utils.format_dt(parse_time(report["start"]), "d")
            names = ", ".join(discord.utils.escape_markdown(st["name"]) for st in report["participants"].values())
            lines.append(
                f"• **[#{report['id']}]({battle_url(report)})** · {date} · **{report['total_players']}p** · "
                f"**{report['total_kills']}** bajas · `{fmt_compact(report['total_fame'])}` fama\n  ↳ {names}"
            )
            options.append(
                discord.SelectOption(
                    label=f"Batalla #{report['id']} ({report['total_players']}p · {report['total_kills']} bajas)"[:100],
                    value=str(report["id"]),
                    description=f"{names} · {fmt_compact(report['total_fame'])} fama"[:100],
                )
            )

        title = f"Batallas Recientes · {filter_name}" if filter_name else "Batallas Recientes del Escuadrón"
        items: list[ui.Item] = [
            ui.TextDisplay(
                _clip(
                    f"## ⚔️ {title}\n"
                    + ("\n".join(lines) if lines else "_Todavía no hay reportes registrados para esta consulta._")
                    + f"\n-# Últimos 30 días · Mínimo {bot.settings.battle_min_players} participantes"
                )
            )
        ]
        if options:
            select = ui.Select(placeholder="Selecciona una batalla para abrir su Sala de Guerra...", options=options)
            select.callback = self._on_select
            items.append(ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small))
            items.append(ui.ActionRow(select))
        self.add_item(ui.Container(*items, accent_colour=_accent("#7fb4f7")))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        raw = interaction.data.get("values", [""])[0] if isinstance(interaction.data, dict) else ""
        if not raw.isdigit():
            return
        battle_id = int(raw)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = await self.bot.tracking.get_battle_report(battle_id)
        except AlbionError:
            await interaction.followup.send("No pude abrir la Sala de Guerra para esta batalla.", ephemeral=True)
            return
        cfg = self.bot.store.get_guild_config(interaction.guild_id)
        diag = diagnose_battle(report, self.bot.settings.players, roast_level=cfg.roast_level, enable_tourist_alert=cfg.enable_tourist_alert)
        png = await self.bot.cards.build_battle(report, diag)
        filename = f"batalla-{battle_id}.png"
        view = BattleLayoutView(report, self.bot.settings.players, diag, filename, self.bot.emoji_bank, include_poll=cfg.enable_polls)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()


class CommandCenterLayoutView(ui.LayoutView):
    """Interactive all-in-one Botmeh HQ launched by /panel."""

    def __init__(self, bot: Botmeh, guild_id: int | None, *, gold_price: int | None = None):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild_id = guild_id
        cfg = bot.store.get_guild_config(guild_id)
        combat_ch = bot.store.channel_id(guild_id, "combat") if guild_id else None
        battle_ch = bot.store.channel_id(guild_id, "battle") if guild_id else None

        combats_n = bot.store.count_activity("combat")
        battles_n = bot.store.count_activity("battle")
        recent_zvz = bot.tracking.recent_battles(datetime.now(timezone.utc) - BATTLE_HISTORY)
        gold_txt = f"{fmt_int(gold_price)} silver" if gold_price else "No consultado"

        status_ansi = (
            "```ansi\n"
            f"{ANSI_CYAN}ESCUADRÓN {ANSI_RESET} {len(bot.settings.players)} jugadores vigilados en Albion Américas\n"
            f"{ANSI_GREEN}ARCHIVO   {ANSI_RESET} {combats_n} combates · {battles_n} batallas ({len(recent_zvz)} en 30d)\n"
            f"{ANSI_YELLOW}ORO LIVE  {ANSI_RESET} {gold_txt} · Sarcasmo: {cfg.roast_level.upper()}\n"
            "```"
        )
        channels_line = (
            f"📡 **Killbot:** {f'<#{combat_ch}>' if combat_ch else '`Sin asignar`'} · "
            f"**Batallas:** {f'<#{battle_ch}>' if battle_ch else '`Sin asignar`'}"
        )

        player_select = ui.Select(
            placeholder="🔍 Abrir expediente visual instantáneo de un jugador...",
            options=[
                discord.SelectOption(label=name, value=pid, description="Ver radiografía forense, arquetipo y veredicto")
                for pid, name in bot.settings.players.items()
            ][:25],
        )
        player_select.callback = self._on_pick_player

        btn_salon = ui.Button(label="Salón de Infamia", emoji="🏆", style=discord.ButtonStyle.primary)
        btn_battles = ui.Button(label="Últimas Batallas", emoji="⚔️", style=discord.ButtonStyle.secondary)
        btn_zvz = ui.Button(label="ZvZ 30d", emoji="📊", style=discord.ButtonStyle.secondary)
        btn_salon.callback = self._open_salon
        btn_battles.callback = self._open_battles
        btn_zvz.callback = self._open_zvz

        self.add_item(
            ui.Container(
                ui.Section(
                    ui.TextDisplay(
                        f"## {bot.emoji_bank.gato} Centro de Comando · Botmeh\n"
                        f"Vigilancia satírica, autopsias forenses, precios en vivo y tribunal PvP para Albion Américas."
                    ),
                    accessory=OpenConfigModalButton(),
                ),
                ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
                ui.TextDisplay(f"{channels_line}\n{status_ansi}"),
                ui.ActionRow(player_select),
                ui.ActionRow(btn_salon, btn_battles, btn_zvz),
                accent_colour=_accent("#fbbf24"),
            )
        )

    async def _on_pick_player(self, interaction: discord.Interaction) -> None:
        pid = interaction.data.get("values", [""])[0] if isinstance(interaction.data, dict) else ""
        if pid not in self.bot.settings.players:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            profile = await self.bot.albion.player_profile(pid)
        except AlbionError:
            await interaction.followup.send("Gameinfo no respondió para este jugador.", ephemeral=True)
            return
        zvz_rows = {r["id"]: r for r in self.bot.tracking.squad_battle_summary(30)}
        history = self.bot.store.player_recent_combats(pid, limit=12)
        weapons = []
        for ev in history:
            side = ev["Killer"] if (ev.get("Killer") or {}).get("Id") == pid else ev["Victim"]
            mh = ((side.get("Equipment") or {}).get("MainHand") or {}).get("Type")
            if mh:
                weapons.append(mh)
        cfg = self.bot.store.get_guild_config(interaction.guild_id)
        diag = diagnose_profile(profile, zvz_rows.get(pid), weapons, roast_level=cfg.roast_level)
        png = await self.bot.cards.build_dossier(profile, diag, battle_summary=zvz_rows.get(pid), recent_weapons=weapons)
        filename = f"expediente-{pid}.png"
        view = DossierLayoutView(profile, diag, filename, self.bot.emoji_bank)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()

    async def _open_salon(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        view, file = await build_squad_board_response(self.bot, mode="career", days=30)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()

    async def _open_zvz(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        view, file = await build_squad_board_response(self.bot, mode="zvz", days=30)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()

    async def _open_battles(self, interaction: discord.Interaction) -> None:
        reports = self.bot.tracking.recent_battles(datetime.now(timezone.utc) - BATTLE_HISTORY)
        view = BattleBrowserLayoutView(self.bot, reports)
        await interaction.response.send_message(view=view, ephemeral=True)

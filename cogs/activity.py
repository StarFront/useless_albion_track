from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from io import BytesIO
from typing import TYPE_CHECKING

import discord
from discord import app_commands, ui
from discord.ext import commands, tasks

from albion import AlbionError, AlbionNotFound, combat_ids, parse_time
from embeds import battle_ansi_squad, battle_url
from emojis import EmojiBank
from satire import (
    diagnose_battle,
    diagnose_combat,
    diagnose_duel,
    diagnose_profile,
    fmt_compact,
    fmt_int,
)
from tracking import BATTLE_HISTORY
from views import (
    BattleBrowserLayoutView,
    BattleFileButton,
    BattleGuildsButton,
    BattleLayoutView,
    BattleLeadersButton,
    BattlePollButton,
    BotmehConfigModal,
    CombatHistoryBrowserView,
    CombatLayoutView,
    CommandCenterLayoutView,
    DossierLayoutView,
    DuelLayoutView,
    OpenConfigModalButton,
    SimpleNoticeLayout,
    build_squad_board_response,
    build_tribunal_poll,
)

if TYPE_CHECKING:
    from bot import Botmeh


logger = logging.getLogger(__name__)
EVENT_URL_RE = re.compile(r"(?:killboard/kill/|Evento\s*#)(\d{6,16})", re.IGNORECASE)
BATTLE_URL_RE = re.compile(r"(?:battles/|Batalla\s*#)(\d{6,16})", re.IGNORECASE)


class Activity(commands.Cog):
    killbot = app_commands.Group(name="killbot", description="Kills, muertes y autopsias forenses", guild_only=True)
    battles = app_commands.Group(name="batallas", description="Sala de guerra y auditoría ZvZ", guild_only=True)
    configure = app_commands.Group(
        name="configurar",
        description="Configura los avisos y el sarcasmo de Botmeh",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: Botmeh):
        self.bot = bot
        self.tracking = bot.tracking
        self.settings = bot.settings
        self.store = bot.store
        self.players = self.settings.players
        self.emoji_bank = getattr(bot, "emoji_bank", None) or EmojiBank(self.settings.background)
        self._presence_index = 0
        self.combat_loop.change_interval(seconds=self.settings.kill_poll_seconds)
        self.battle_loop.change_interval(seconds=self.settings.battle_poll_seconds)
        self.judge_ctx_menu = app_commands.ContextMenu(
            name="🔎 Juzgar con Botmeh",
            callback=self.judge_message_context,
        )

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.judge_ctx_menu)
        self.combat_loop.start()
        self.battle_loop.start()
        self.presence_loop.start()

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.judge_ctx_menu.name, type=self.judge_ctx_menu.type)
        loops = (self.combat_loop, self.battle_loop, self.presence_loop)
        running = [loop.get_task() for loop in loops if loop.get_task() is not None]
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    @tasks.loop()
    async def combat_loop(self) -> None:
        try:
            await self.tracking.collect_combat()
        except Exception:
            logger.exception("Falló la actualización del killbot.")
        await self.publish("combat")

    @tasks.loop()
    async def battle_loop(self) -> None:
        try:
            await self.tracking.collect_battles()
        except Exception:
            logger.exception("Falló la actualización de batallas.")
        await self.publish("battle")

    @tasks.loop(minutes=5)
    async def presence_loop(self) -> None:
        try:
            combats = self.store.count_activity("combat")
            battles = self.store.count_activity("battle")
            gold = await self.bot.albion.gold_price()
            statuses = [
                f"Auditando {len(self.players)} jugadores en Américas 🤨",
                f"Juzgando {combats} combates y {battles} ZvZ · /panel",
                "Buscando turistas ZvZ 0/0/0 🧳",
                f"Oro a {fmt_int(gold)} silver · /salon" if gold else "Calculando donaciones de silver 🪙",
            ]
            text = statuses[self._presence_index % len(statuses)]
            self._presence_index += 1
            await self.bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name=text))
        except Exception:
            logger.debug("No se pudo rotar el estado de presencia.", exc_info=True)

    @combat_loop.before_loop
    @battle_loop.before_loop
    @presence_loop.before_loop
    async def before_poll(self) -> None:
        await self.bot.wait_until_ready()

    @staticmethod
    def channel_is_available(channel: discord.TextChannel, kind: str) -> bool:
        if channel.guild.me is None:
            return False
        perms = channel.permissions_for(channel.guild.me)
        return bool(
            perms.view_channel
            and perms.send_messages
            and (kind != "combat" or perms.attach_files)
        )

    async def _build_combat_payload(
        self, event: dict, guild_id: int | None
    ) -> tuple[CombatLayoutView, discord.File]:
        cfg = self.store.get_guild_config(guild_id)
        enriched = await self.tracking.enrich_combat(event, enable_silver=cfg.enable_silver)
        focus_id = (
            enriched["Victim"]["Id"]
            if (enriched.get("Victim") or {}).get("Id") in self.players
            else (enriched.get("Killer") or {}).get("Id")
        )
        streak = (
            self.tracking.compute_streak(focus_id, enriched)
            if cfg.enable_streaks and focus_id in self.players
            else None
        )
        diag = diagnose_combat(
            enriched,
            self.players,
            roast_level=cfg.roast_level,
            streak=streak,
            spoiler_humiliation=cfg.spoiler_humiliation,
        )
        png = await self.bot.cards.build_combat(enriched, diag)
        filename = f"killbot-{enriched['EventId']}.png"
        view = CombatLayoutView(enriched, diag, filename, self.emoji_bank, include_poll=cfg.enable_polls)
        return view, discord.File(BytesIO(png), filename=filename)

    async def _build_battle_payload(
        self, report: dict, guild_id: int | None, *, with_image: bool = True
    ) -> tuple[ui.LayoutView, discord.File | None]:
        cfg = self.store.get_guild_config(guild_id)
        diag = diagnose_battle(
            report,
            self.players,
            roast_level=cfg.roast_level,
            enable_tourist_alert=cfg.enable_tourist_alert,
        )
        if with_image and getattr(self.bot, "cards", None) is not None:
            png = await self.bot.cards.build_battle(report, diag)
            filename = f"batalla-{report['id']}.png"
            view = BattleLayoutView(
                report,
                self.players,
                diag,
                filename,
                self.emoji_bank,
                include_poll=cfg.enable_polls,
            )
            return view, discord.File(BytesIO(png), filename=filename)

        # Fallback text+ANSI Components V2 when channel lacks attach_files
        battle_id = int(report["id"])
        view = ui.LayoutView(timeout=None)
        buttons: list[ui.Item] = [
            BattleLeadersButton(battle_id),
            BattleGuildsButton(battle_id),
            BattleFileButton(battle_id),
        ]
        if cfg.enable_polls:
            buttons.append(BattlePollButton(battle_id))
        buttons.append(ui.Button(label="Ver Web", style=discord.ButtonStyle.link, url=battle_url(report)))
        view.add_item(
            ui.Container(
                ui.TextDisplay(
                    f"## ⚔️ {diag.headline}\n"
                    f"`{diag.stamp}` · **{report['total_players']}** jugadores · **{report['total_kills']}** bajas · "
                    f"**{fmt_compact(report['total_fame'])}** fama"
                ),
                ui.TextDisplay(f"{self.emoji_bank.gato} {diag.chronicle}\n{battle_ansi_squad(report, self.players, diag)}"),
                ui.Separator(visible=True, spacing=discord.SeparatorSpacing.small),
                ui.ActionRow(*buttons),
                accent_colour=discord.Color.from_str(diag.accent_hex),
            )
        )
        return view, None

    async def publish(self, kind: str) -> None:
        def eligible(payload: dict) -> bool:
            if kind == "combat":
                return not combat_ids(payload).isdisjoint(self.players)
            return (
                payload["total_players"] >= self.settings.battle_min_players
                and not self.players.keys().isdisjoint(payload["participants"])
            )

        for destination in self.store.destinations(kind):
            channel = self.bot.get_channel(destination.channel_id)
            if (
                not isinstance(channel, discord.TextChannel)
                or channel.guild.id != destination.guild_id
                or not self.channel_is_available(channel, kind)
            ):
                logger.warning("Canal de %s no disponible o sin permisos (ID %s).", kind, destination.channel_id)
                continue
            perms = channel.permissions_for(channel.guild.me)
            can_attach = bool(perms.attach_files)
            for activity_id, payload in self.store.pending(kind, destination, eligible):
                file = None
                try:
                    if kind == "combat":
                        view, file = await self._build_combat_payload(payload, destination.guild_id)
                    else:
                        view, file = await self._build_battle_payload(
                            payload, destination.guild_id, with_image=can_attach
                        )
                    if self.store.channel_id(destination.guild_id, kind) != channel.id:
                        break
                    nonce_input = f"{channel.id}:{kind}:{activity_id}"
                    nonce = hashlib.blake2s(nonce_input.encode(), digest_size=10).hexdigest()
                    kwargs = {"view": view, "nonce": nonce}
                    if file is not None:
                        kwargs["file"] = file
                    message = await channel.send(**kwargs)
                    self.store.mark_sent(destination.guild_id, kind, activity_id, message.id)
                except discord.HTTPException as exc:
                    logger.warning("No se pudo enviar %s #%s al canal %s: %s", kind, activity_id, channel.id, exc)
                    break
                except Exception:
                    logger.exception("Falló el procesamiento de %s #%s.", kind, activity_id)
                finally:
                    if file is not None:
                        file.close()

    def resolve_player(self, name: str) -> str | None:
        query = name.strip().casefold()
        return next((player_id for player_id, value in self.players.items() if value.casefold() == query), None)

    async def resolve_any_player(self, name: str) -> tuple[str | None, str]:
        tracked_id = self.resolve_player(name)
        if tracked_id is not None:
            return tracked_id, self.players[tracked_id]
        matches = await self.bot.albion.search_player(name)
        if not matches:
            return None, name
        exact = next((p for p in matches if (p.get("Name") or "").casefold() == name.strip().casefold()), matches[0])
        return exact["Id"], exact.get("Name") or name

    async def _recent_weapons_for(self, player_id: str) -> list[str]:
        history = self.store.player_recent_combats(player_id, limit=14)
        if not history:
            try:
                history = await self.tracking.player_combat_history(player_id, limit=10)
            except AlbionError:
                history = []
        weapons = []
        for ev in history:
            side = ev["Killer"] if (ev.get("Killer") or {}).get("Id") == player_id else ev["Victim"]
            mh = ((side.get("Equipment") or {}).get("MainHand") or {}).get("Type")
            if mh:
                weapons.append(mh)
        return weapons

    # =========================================================================
    # TOP-LEVEL SLASH COMMANDS
    # =========================================================================

    @app_commands.command(name="panel", description="Abre el Centro de Comando interactivo de Botmeh")
    @app_commands.guild_only()
    async def panel_command(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        gold = await self.bot.albion.gold_price()
        view = CommandCenterLayoutView(self.bot, interaction.guild_id, gold_price=gold)
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="expediente", description="Radiografía forense y veredicto satírico de un jugador")
    @app_commands.describe(jugador="Jugador seguido o cualquier nombre de Albion Américas", publico="Mostrar en el canal para todos")
    @app_commands.guild_only()
    async def dossier_command(self, interaction: discord.Interaction, jugador: str, publico: bool = True) -> None:
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        player_id, display_name = await self.resolve_any_player(jugador)
        if player_id is None:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Jugador fantasma", f"No encontré a **{discord.utils.escape_markdown(jugador)}** en Albion Américas.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        profile = await self.bot.albion.player_profile(player_id)
        zvz_map = {r["id"]: r for r in self.tracking.squad_battle_summary(30)}
        weapons = await self._recent_weapons_for(player_id) if player_id in self.players else []
        cfg = self.store.get_guild_config(interaction.guild_id)
        diag = diagnose_profile(profile, zvz_map.get(player_id), weapons, roast_level=cfg.roast_level)
        png = await self.bot.cards.build_dossier(profile, diag, battle_summary=zvz_map.get(player_id), recent_weapons=weapons)
        filename = f"expediente-{player_id}.png"
        view = DossierLayoutView(
            profile,
            diag,
            filename,
            self.bot.emoji_bank,
            subtitle="EXPEDIENTE OFICIAL DEL ESCUADRÓN" if player_id in self.players else f"INVESTIGACIÓN EXTERNA · {display_name.upper()}",
        )
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    @app_commands.command(name="duelo", description="Enfrenta cara a cara las estadísticas de dos jugadores")
    @app_commands.describe(jugador1="Primer contendiente", jugador2="Segundo contendiente", publico="Publicar en el canal")
    @app_commands.guild_only()
    async def duel_command(
        self, interaction: discord.Interaction, jugador1: str, jugador2: str, publico: bool = True
    ) -> None:
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        (id1, _), (id2, _) = await asyncio.gather(
            self.resolve_any_player(jugador1),
            self.resolve_any_player(jugador2),
        )
        if id1 is None or id2 is None:
            missing = jugador1 if id1 is None else jugador2
            await interaction.followup.send(
                view=SimpleNoticeLayout("Contendiente no encontrado", f"No encontré a **{discord.utils.escape_markdown(missing)}** en Albion Américas.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        if id1 == id2:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Espejismo detectado", "Comparar a alguien consigo mismo siempre termina en empate y sospecha.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        p1, p2 = await asyncio.gather(self.bot.albion.player_profile(id1), self.bot.albion.player_profile(id2))
        zvz_map = {r["id"]: r for r in self.tracking.squad_battle_summary(30)}
        diag = diagnose_duel(p1, p2, zvz_map.get(id1), zvz_map.get(id2))
        png = await self.bot.cards.build_duel(p1, p2, diag, left_zvz=zvz_map.get(id1), right_zvz=zvz_map.get(id2))
        filename = f"duelo-{id1[:6]}-{id2[:6]}.png"
        view = DuelLayoutView(p1, p2, diag, filename, self.bot.emoji_bank)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    @app_commands.command(name="salon", description="Salón de la Fama y la Vergüenza del escuadrón")
    @app_commands.describe(dias="Ventana de días para premios ZvZ (1 a 30)", publico="Publicar en el canal")
    @app_commands.guild_only()
    async def hall_command(
        self, interaction: discord.Interaction, dias: app_commands.Range[int, 1, 30] = 30, publico: bool = True
    ) -> None:
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        view, file = await build_squad_board_response(self.bot, mode="career", days=dias)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    @app_commands.command(name="tribunal", description="Abre una encuesta satírica del Tribunal del Gato")
    @app_commands.describe(
        pregunta="Pregunta del juicio",
        opcion1="Primera opción",
        opcion2="Segunda opción",
        opcion3="Tercera opción (opcional)",
        opcion4="Cuarta opción (opcional)",
        horas="Duración en horas (1 a 72)",
    )
    @app_commands.guild_only()
    async def tribunal_command(
        self,
        interaction: discord.Interaction,
        pregunta: str,
        opcion1: str,
        opcion2: str,
        opcion3: str | None = None,
        opcion4: str | None = None,
        horas: app_commands.Range[int, 1, 72] = 24,
    ) -> None:
        options = tuple(opt.strip() for opt in (opcion1, opcion2, opcion3, opcion4) if opt and opt.strip())
        poll = build_tribunal_poll(f"🤨 Tribunal Botmeh: {pregunta.strip()}", options, hours=horas)
        await interaction.response.send_message(poll=poll)

    # =========================================================================
    # /configurar GROUP
    # =========================================================================

    @configure.command(name="canales", description="Elige dónde se publican el killbot y las batallas")
    @app_commands.describe(killbot="Canal de kills y muertes", batallas="Canal de reportes de batallas")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def channels(
        self, interaction: discord.Interaction, killbot: discord.TextChannel, batallas: discord.TextChannel
    ) -> None:
        if not self.channel_is_available(killbot, "combat"):
            await interaction.response.send_message(
                view=SimpleNoticeLayout(
                    "Permisos faltantes",
                    f"En {killbot.mention} necesito **Ver canal**, **Enviar mensajes** y **Adjuntar archivos**.",
                    accent="#fb7185",
                ),
                ephemeral=True,
            )
            return
        if not self.channel_is_available(batallas, "battle"):
            await interaction.response.send_message(
                view=SimpleNoticeLayout(
                    "Permisos faltantes",
                    f"En {batallas.mention} necesito **Ver canal** y **Enviar mensajes** (y **Adjuntar archivos** para infografías).",
                    accent="#fb7185",
                ),
                ephemeral=True,
            )
            return
        self.store.set_channels(interaction.guild_id, killbot.id, batallas.id, datetime.now(timezone.utc))
        view = ui.LayoutView(timeout=None)
        view.add_item(
            ui.Container(
                ui.Section(
                    ui.TextDisplay(
                        f"## {self.bot.emoji_bank.gato} Canales configurados\n"
                        f"• **Killbot:** {killbot.mention}\n"
                        f"• **Batallas ZvZ:** {batallas.mention}\n"
                        f"-# Usa el botón lateral para ajustar el sarcasmo y los módulos activos."
                    ),
                    accessory=OpenConfigModalButton(),
                ),
                accent_colour=discord.Color.from_str("#34d399"),
            )
        )
        await interaction.response.send_message(view=view, ephemeral=True)

    @configure.command(name="panel", description="Abre el modal interactivo de configuración satírica")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def configure_panel(self, interaction: discord.Interaction) -> None:
        if interaction.guild_id is None:
            await interaction.response.send_message("Solo disponible dentro de un servidor.", ephemeral=True)
            return
        await interaction.response.send_modal(BotmehConfigModal(self.bot, interaction.guild_id))

    # =========================================================================
    # /killbot GROUP
    # =========================================================================

    @killbot.command(name="jugadores", description="Muestra la plantilla vigilada y su resumen en vivo")
    async def tracked_players(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        view, file = await build_squad_board_response(self.bot, mode="career", days=30)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=True)
        finally:
            file.close()

    @killbot.command(name="ultimo", description="Muestra el último kill o muerte de un jugador")
    @app_commands.describe(jugador="Jugador seguido", publico="Publicar en el canal para todos")
    async def last_combat(self, interaction: discord.Interaction, jugador: str, publico: bool = False) -> None:
        player_id = self.resolve_player(jugador)
        if player_id is None:
            await interaction.response.send_message("Escoge un jugador de la lista.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        event = await self.tracking.latest_combat(player_id)
        if event is None:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Sin actividad", "La API no devolvió kills o muertes para ese jugador.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        view, file = await self._build_combat_payload(event, interaction.guild_id)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    @killbot.command(name="historial", description="Navega interactivamente las últimas kills y muertes de un jugador")
    @app_commands.describe(jugador="Jugador seguido", publico="Publicar en el canal")
    async def combat_history(self, interaction: discord.Interaction, jugador: str, publico: bool = False) -> None:
        player_id = self.resolve_player(jugador)
        if player_id is None:
            await interaction.response.send_message("Escoge un jugador de la lista.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        events = await self.tracking.player_combat_history(player_id, limit=15)
        if not events:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Archivo vacío", "No encontré combates recientes para este jugador.", accent="#fbbf24"),
                ephemeral=True,
            )
            return
        cfg = self.store.get_guild_config(interaction.guild_id)
        events[0] = await self.tracking.enrich_combat(events[0], enable_silver=cfg.enable_silver)
        diag = diagnose_combat(events[0], self.players, roast_level=cfg.roast_level)
        png = await self.bot.cards.build_combat(events[0], diag)
        filename = f"hist-{events[0]['EventId']}.png"
        view = CombatHistoryBrowserView(self.bot, player_id, events, 0, diag, filename)
        file = discord.File(BytesIO(png), filename=filename)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    # =========================================================================
    # /batallas GROUP
    # =========================================================================

    @battles.command(name="recientes", description="Explora las últimas batallas del escuadrón con menú interactivo")
    @app_commands.describe(jugador="Filtra los reportes por jugador")
    async def recent_battles(self, interaction: discord.Interaction, jugador: str | None = None) -> None:
        player_id = self.resolve_player(jugador) if jugador is not None else None
        if jugador is not None and player_id is None:
            await interaction.response.send_message("Escoge un jugador de la lista.", ephemeral=True)
            return
        reports = self.tracking.recent_battles(datetime.now(timezone.utc) - BATTLE_HISTORY)
        if player_id is not None:
            reports = [report for report in reports if player_id in report["participants"]]
        view = BattleBrowserLayoutView(
            self.bot,
            reports,
            filter_name=self.players[player_id] if player_id else None,
        )
        await interaction.response.send_message(view=view, ephemeral=True)

    @battles.command(name="participacion", description="Infografía de participación, daño, curación y turistas ZvZ")
    @app_commands.describe(dias="Días del historial a consultar (1 a 30)", publico="Publicar en el canal")
    async def participation(
        self, interaction: discord.Interaction, dias: app_commands.Range[int, 1, 30] = 30, publico: bool = True
    ) -> None:
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        view, file = await build_squad_board_response(self.bot, mode="zvz", days=dias)
        try:
            await interaction.followup.send(view=view, file=file, ephemeral=not publico)
        finally:
            file.close()

    @battles.command(name="detalle", description="Abre la Sala de Guerra visual de una batalla por su ID")
    @app_commands.describe(id="ID numérico de batalla de Albion Américas", publico="Publicar en el canal")
    async def battle_detail(self, interaction: discord.Interaction, id: str, publico: bool = False) -> None:
        if not id.isascii() or not id.isdecimal() or not 1 <= len(id) <= 16 or int(id) == 0:
            await interaction.response.send_message("Introduce un ID de batalla válido.", ephemeral=True)
            return
        battle_id = int(id)
        await interaction.response.defer(ephemeral=not publico, thinking=True)
        try:
            report = await self.tracking.get_battle_report(battle_id)
        except AlbionNotFound:
            await interaction.followup.send(
                view=SimpleNoticeLayout("Batalla no encontrada", f"No encontré la batalla **#{battle_id}** en Albion Américas.", accent="#fb7185"),
                ephemeral=True,
            )
            return
        view, file = await self._build_battle_payload(report, interaction.guild_id, with_image=True)
        try:
            kwargs = {"view": view, "ephemeral": not publico}
            if file is not None:
                kwargs["file"] = file
            await interaction.followup.send(**kwargs)
        finally:
            if file is not None:
                file.close()

    # =========================================================================
    # CONTEXT MENU COMMAND ("🔎 Juzgar con Botmeh")
    # =========================================================================

    async def judge_message_context(self, interaction: discord.Interaction, message: discord.Message) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        chunks = [message.content or ""]
        for embed in message.embeds:
            chunks.extend(filter(None, [embed.title, embed.description, embed.url, embed.footer.text if embed.footer else None]))
        for comp in message.components:
            chunks.append(str(comp.to_dict()))
        haystack = "\n".join(chunks)

        ev_match = EVENT_URL_RE.search(haystack)
        if ev_match:
            event = await self.tracking.get_combat_event(int(ev_match.group(1)))
            if event:
                view, file = await self._build_combat_payload(event, interaction.guild_id)
                try:
                    await interaction.followup.send(view=view, file=file, ephemeral=True)
                finally:
                    file.close()
                return

        bt_match = BATTLE_URL_RE.search(haystack)
        if bt_match:
            try:
                report = await self.tracking.get_battle_report(int(bt_match.group(1)))
                view, file = await self._build_battle_payload(report, interaction.guild_id, with_image=True)
                try:
                    kwargs = {"view": view, "ephemeral": True}
                    if file is not None:
                        kwargs["file"] = file
                    await interaction.followup.send(**kwargs)
                finally:
                    if file is not None:
                        file.close()
                return
            except AlbionError:
                pass

        for pid, name in self.players.items():
            if name.casefold() in haystack.casefold():
                profile = await self.bot.albion.player_profile(pid)
                zvz_map = {r["id"]: r for r in self.tracking.squad_battle_summary(30)}
                weapons = await self._recent_weapons_for(pid)
                cfg = self.store.get_guild_config(interaction.guild_id)
                diag = diagnose_profile(profile, zvz_map.get(pid), weapons, roast_level=cfg.roast_level)
                png = await self.bot.cards.build_dossier(profile, diag, battle_summary=zvz_map.get(pid), recent_weapons=weapons)
                filename = f"juicio-{pid}.png"
                view = DossierLayoutView(profile, diag, filename, self.bot.emoji_bank)
                file = discord.File(BytesIO(png), filename=filename)
                try:
                    await interaction.followup.send(view=view, file=file, ephemeral=True)
                finally:
                    file.close()
                return

        await interaction.followup.send(
            view=SimpleNoticeLayout(
                f"{self.bot.emoji_bank.gato} Nada incriminatorio detectado",
                "No encontré ningún ID de combate, batalla ni jugador seguido en ese mensaje. Usa `/panel` o `/expediente`.",
                accent="#fbbf24",
            ),
            ephemeral=True,
        )

    # =========================================================================
    # AUTOCOMPLETES
    # =========================================================================

    @last_combat.autocomplete("jugador")
    @combat_history.autocomplete("jugador")
    @recent_battles.autocomplete("jugador")
    @dossier_command.autocomplete("jugador")
    @duel_command.autocomplete("jugador1")
    @duel_command.autocomplete("jugador2")
    async def player_options(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [
            app_commands.Choice(name=name, value=name)
            for name in self.players.values()
            if current.casefold() in name.casefold()
        ][:25]


async def setup(bot: Botmeh) -> None:
    await bot.add_cog(Activity(bot))

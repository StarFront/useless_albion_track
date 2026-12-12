from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from albion import AlbionError, AlbionNotFound, combat_ids, parse_time
from embeds import BATTLE_COLOR, battle_embed, battle_url, combat_message, count
from tracking import BATTLE_HISTORY

if TYPE_CHECKING:
    from bot import Botmeh


logger = logging.getLogger(__name__)


class Activity(commands.Cog):
    killbot = app_commands.Group(name="killbot", description="Kills y muertes de los jugadores", guild_only=True)
    battles = app_commands.Group(name="batallas", description="Participación en batallas de Albion", guild_only=True)
    configure = app_commands.Group(
        name="configurar",
        description="Configura los avisos en Discord",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: Botmeh):
        self.bot = bot
        self.tracking = bot.tracking
        self.settings = bot.settings
        self.store = bot.store
        self.players = self.settings.players
        self.combat_loop.change_interval(seconds=self.settings.kill_poll_seconds)
        self.battle_loop.change_interval(seconds=self.settings.battle_poll_seconds)

    async def cog_load(self) -> None:
        self.combat_loop.start()
        self.battle_loop.start()

    async def cog_unload(self) -> None:
        loops = (self.combat_loop, self.battle_loop)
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

    @combat_loop.before_loop
    @battle_loop.before_loop
    async def before_poll(self) -> None:
        await self.bot.wait_until_ready()

    @staticmethod
    def channel_is_available(channel: discord.TextChannel, kind: str) -> bool:
        if channel.guild.me is None:
            return False
        perms = channel.permissions_for(channel.guild.me)
        return bool(
            perms.view_channel and perms.send_messages and perms.embed_links
            and (kind != "combat" or perms.attach_files)
        )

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
            for activity_id, payload in self.store.pending(kind, destination, eligible):
                file = None
                try:
                    if kind == "combat":
                        embed, file = await combat_message(payload, self.players, self.bot.cards)
                    else:
                        embed = battle_embed(payload, self.players)
                    if self.store.channel_id(destination.guild_id, kind) != channel.id:
                        break
                    nonce_input = f"{channel.id}:{kind}:{activity_id}"
                    nonce = hashlib.blake2s(nonce_input.encode(), digest_size=10).hexdigest()
                    message = await channel.send(embed=embed, file=file, nonce=nonce)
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

    @configure.command(name="canales", description="Elige dónde se publican el killbot y las batallas")
    @app_commands.describe(killbot="Canal de kills y muertes", batallas="Canal de reportes de batallas")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def channels(
        self, interaction: discord.Interaction, killbot: discord.TextChannel, batallas: discord.TextChannel,
    ) -> None:
        if not self.channel_is_available(killbot, "combat"):
            await interaction.response.send_message(
                f"En {killbot.mention} necesito ver el canal, enviar mensajes, insertar enlaces y adjuntar archivos.",
                ephemeral=True,
            )
            return
        if not self.channel_is_available(batallas, "battle"):
            await interaction.response.send_message(
                f"En {batallas.mention} necesito ver el canal, enviar mensajes e insertar enlaces.", ephemeral=True
            )
            return
        self.store.set_channels(interaction.guild_id, killbot.id, batallas.id, datetime.now(timezone.utc))
        await interaction.response.send_message(
            f"El killbot publicará en {killbot.mention} y los reportes de batallas en {batallas.mention}.",
            ephemeral=True,
        )

    @killbot.command(name="jugadores", description="Muestra los jugadores seguidos en Albion Américas")
    async def tracked_players(self, interaction: discord.Interaction) -> None:
        lines = [
            f"**{discord.utils.escape_markdown(name)}** · `{player_id}`"
            for player_id, name in self.players.items()
        ]
        embed = discord.Embed(title="Jugadores seguidos en Albion Américas", description="\n".join(lines))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @killbot.command(name="ultimo", description="Muestra el último kill o muerte de un jugador")
    @app_commands.describe(jugador="Jugador seguido")
    async def last_combat(self, interaction: discord.Interaction, jugador: str) -> None:
        player_id = self.resolve_player(jugador)
        if player_id is None:
            await interaction.response.send_message("Escoge un jugador de la lista.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        event = await self.tracking.latest_combat(player_id)
        if event is None:
            await interaction.followup.send("La API no devolvió kills o muertes para ese jugador.", ephemeral=True)
            return
        embed, file = await combat_message(event, self.players, self.bot.cards)
        try:
            await interaction.followup.send(embed=embed, file=file, ephemeral=True)
        finally:
            file.close()

    @battles.command(name="recientes", description="Muestra las últimas batallas de los jugadores seguidos")
    @app_commands.describe(jugador="Filtra los reportes por jugador")
    async def recent_battles(self, interaction: discord.Interaction, jugador: str | None = None) -> None:
        player_id = self.resolve_player(jugador) if jugador is not None else None
        if jugador is not None and player_id is None:
            await interaction.response.send_message("Escoge un jugador de la lista.", ephemeral=True)
            return
        reports = self.tracking.recent_battles(datetime.now(timezone.utc) - BATTLE_HISTORY)
        if player_id is not None:
            reports = [report for report in reports if player_id in report["participants"]]
        lines = []
        for report in reports[:10]:
            date = discord.utils.format_dt(parse_time(report["start"]), "d")
            names = ", ".join(
                discord.utils.escape_markdown(stats["name"]) for stats in report["participants"].values()
            )
            lines.append(f"[#{report['id']}]({battle_url(report)}) · {date} · {report['total_players']} jugadores\n{names}")
        description = "\n\n".join(lines) or "Todavía no hay reportes registrados para esta consulta."
        embed = discord.Embed(title="Batallas recientes", description=description, color=BATTLE_COLOR)
        embed.set_footer(text=f"Últimos 30 días · Mínimo de {self.settings.battle_min_players} participantes")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @last_combat.autocomplete("jugador")
    @recent_battles.autocomplete("jugador")
    async def player_options(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [
            app_commands.Choice(name=name, value=name)
            for name in self.players.values()
            if current.casefold() in name.casefold()
        ][:25]

    @battles.command(name="participacion", description="Resume batallas, kills y muertes por jugador")
    @app_commands.describe(dias="Días del historial a consultar")
    async def participation(self, interaction: discord.Interaction, dias: app_commands.Range[int, 1, 30] = 30) -> None:
        reports = self.tracking.recent_battles(datetime.now(timezone.utc) - timedelta(days=dias))
        lines = []
        for player_id, name in self.players.items():
            rows = [report["participants"][player_id] for report in reports if player_id in report["participants"]]
            kills = sum(stats["kills"] for stats in rows)
            deaths = sum(stats["deaths"] for stats in rows)
            assists = sum(stats.get("assists", 0) for stats in rows)
            lines.append(
                f"**{discord.utils.escape_markdown(name)}** · {count(len(rows), 'batalla')} · "
                f"{count(kills, 'kill')} · {count(deaths, 'muerte')} · {assists} asist."
            )
        embed = discord.Embed(
            title=f"Participación en los últimos {dias} días", description="\n".join(lines), color=BATTLE_COLOR
        )
        embed.set_footer(text=f"Albion Américas · Mínimo de {self.settings.battle_min_players} participantes")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @battles.command(name="detalle", description="Consulta un reporte de batalla por su ID")
    @app_commands.describe(id="ID numérico de batalla de Albion Américas")
    async def battle_detail(self, interaction: discord.Interaction, id: str) -> None:
        if not id.isascii() or not id.isdecimal() or not 1 <= len(id) <= 16 or int(id) == 0:
            await interaction.response.send_message("Introduce un ID de batalla válido.", ephemeral=True)
            return
        battle_id = int(id)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = self.store.get("battle", battle_id)
            if report is None:
                try:
                    report = await self.bot.albion.archived_battle(battle_id, self.players)
                except AlbionError as archive_error:
                    try:
                        report = await self.bot.albion.gameinfo_battle(battle_id, self.players)
                    except AlbionNotFound:
                        if not isinstance(archive_error, AlbionNotFound):
                            raise archive_error
                        raise
        except AlbionNotFound:
            await interaction.followup.send("No encontré esa batalla en Albion Américas.", ephemeral=True)
            return
        embed = battle_embed(report, self.players)
        if not embed.fields:
            embed.add_field(name="Jugadores seguidos", value="Ninguno figura en este reporte.", inline=False)
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: Botmeh) -> None:
    await bot.add_cog(Activity(bot))

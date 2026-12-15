import asyncio
import logging

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image

from albion import AlbionClient, AlbionError
from config import Settings
from emojis import EmojiBank
from killcard import KillCards
from storage import Store
from tracking import Tracking
from views import PERSISTENT_DYNAMIC_ITEMS, SimpleNoticeLayout


logger = logging.getLogger(__name__)


class Botmeh(commands.Bot):
    def __init__(self, settings: Settings, store: Store, albion: AlbionClient):
        intents = discord.Intents.none()
        intents.guilds = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            help_command=None,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.settings = settings
        self.store = store
        self.albion = albion
        self.tracking = Tracking(settings, albion, store)
        self.cards = KillCards(albion, settings.background, settings.players)
        self.emoji_bank = EmojiBank(settings.background)
        self.tree.on_error = self.on_app_command_error

    async def setup_hook(self) -> None:
        self.add_dynamic_items(*PERSISTENT_DYNAMIC_ITEMS)
        await self.emoji_bank.sync(self)
        await self.load_extension("cogs.activity")
        guild_id = self.settings.guild_id
        if guild_id is not None:
            guild = discord.Object(id=guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
        else:
            synced = await self.tree.sync()
        logger.info("Registrados %s comandos/grupos en Discord.", len(synced))

    async def on_ready(self) -> None:
        logger.info("Conectado a Discord como %s. Auditando %s jugadores.", self.user, len(self.settings.players))

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        original = getattr(error, "original", error)
        if isinstance(error, app_commands.MissingPermissions):
            title = "Permiso insuficiente"
            text = "Necesitas el permiso **Gestionar servidor** para tocar la configuración de Botmeh."
        elif isinstance(original, AlbionError):
            logger.warning("Consulta de Discord: %s", original)
            title = "Albion sin respuesta"
            text = "La API de Albion Américas no respondió a tiempo. Intenta de nuevo en unos momentos."
        else:
            logger.error("Error en un comando de Discord.", exc_info=original)
            title = "Fallo interno del Tribunal"
            text = "No pude completar la acción. El incidente quedó en el registro del bot."
        view = SimpleNoticeLayout(title, text, accent="#fb7185")
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)


async def run(settings: Settings) -> None:
    store = Store(settings.database)
    try:
        connector = aiohttp.TCPConnector(limit=48, limit_per_host=16, ttl_dns_cache=300)
        icon_dir = settings.database.parent / "icons"
        async with aiohttp.ClientSession(connector=connector, headers={"User-Agent": "Botmeh/2.1"}) as session:
            async with Botmeh(settings, store, AlbionClient(session, icon_cache_dir=icon_dir)) as bot:
                await bot.start(settings.token)
    finally:
        store.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.load()
        if not settings.token:
            raise ValueError("Configura DISCORD_TOKEN en el entorno o en el archivo .env.")
        with Image.open(settings.background) as background:
            background.verify()
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Configuración de Botmeh: {exc}") from None
    try:
        asyncio.run(run(settings))
    except discord.LoginFailure:
        raise SystemExit("Discord rechazó DISCORD_TOKEN. Revisa el token del bot.") from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

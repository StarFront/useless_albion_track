from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import discord

from visuals import build_application_emoji_assets


logger = logging.getLogger(__name__)

FALLBACK_EMOJIS: dict[str, str] = {
    "botmeh_gato": "🤨",
    "botmeh_fame": "🔥",
    "botmeh_silver": "🪙",
    "botmeh_kill": "⚔️",
    "botmeh_death": "💀",
    "botmeh_tourist": "🧳",
}


class EmojiBank:
    """Manages Discord Application Emojis with automatic provisioning and Unicode fallback."""

    def __init__(self, background: Path):
        self.background = background
        self._resolved: dict[str, str] = dict(FALLBACK_EMOJIS)
        self._partial: dict[str, discord.PartialEmoji] = {}

    async def sync(self, client: discord.Client) -> None:
        if not hasattr(client, "fetch_application_emojis") or client.application_id is None:
            return
        try:
            existing = {emoji.name: emoji for emoji in await client.fetch_application_emojis()}
        except (discord.HTTPException, discord.ClientException) as exc:
            logger.debug("No se pudieron consultar Application Emojis (%s). Usando Unicode.", exc)
            return

        missing = [name for name in FALLBACK_EMOJIS if name not in existing]
        assets: dict[str, bytes] = {}
        if missing:
            assets = await asyncio.to_thread(build_application_emoji_assets, self.background)

        for name in FALLBACK_EMOJIS:
            emoji = existing.get(name)
            if emoji is None and name in assets:
                try:
                    emoji = await client.create_application_emoji(name=name, image=assets[name])
                    logger.info("Application Emoji creado: %s", name)
                except (discord.HTTPException, discord.ClientException) as exc:
                    logger.debug("No se pudo crear Application Emoji %s (%s).", name, exc)
                    continue
            if emoji is not None:
                self._resolved[name] = str(emoji)
                self._partial[name] = discord.PartialEmoji(name=emoji.name, id=emoji.id, animated=emoji.animated)

    def tag(self, name: str) -> str:
        return self._resolved.get(name, FALLBACK_EMOJIS.get(name, "🤨"))

    def button_emoji(self, name: str) -> discord.PartialEmoji | str:
        return self._partial.get(name, FALLBACK_EMOJIS.get(name, "🤨"))

    @property
    def gato(self) -> str:
        return self.tag("botmeh_gato")

    @property
    def fame(self) -> str:
        return self.tag("botmeh_fame")

    @property
    def silver(self) -> str:
        return self.tag("botmeh_silver")

    @property
    def kill(self) -> str:
        return self.tag("botmeh_kill")

    @property
    def death(self) -> str:
        return self.tag("botmeh_death")

    @property
    def tourist(self) -> str:
        return self.tag("botmeh_tourist")

from pathlib import Path

from albion import AlbionClient
from satire import fmt_int
from visuals import (
    GOLD,
    GREEN,
    RED,
    SLOTS,
    VisualStudio,
    equipment_key,
    render_combat_card,
)


def format_number(number: int) -> str:
    return fmt_int(number)


def combat_style(event: dict, players: dict[str, str]) -> tuple[str, str]:
    killer_tracked = (event.get("Killer") or {}).get("Id") in players
    victim_tracked = (event.get("Victim") or {}).get("Id") in players
    if killer_tracked and victim_tracked:
        return "KILL Y MUERTE", GOLD
    if victim_tracked:
        return "MUERTE", RED
    return "KILL", GREEN


def render_card(event: dict, players: dict[str, str], background: Path, icons: dict) -> bytes:
    return render_combat_card(event, players, background, icons)


class KillCards(VisualStudio):
    def __init__(self, client: AlbionClient, background: Path, players: dict[str, str]):
        super().__init__(client, background, players)

    async def build(self, event: dict, diagnosis=None) -> bytes:
        return await self.build_combat(event, diagnosis)

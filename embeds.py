from datetime import datetime, timezone
from io import BytesIO

import discord

from albion import ALBIONBB_WEB, BATTLES_WEB, KILLBOARD_WEB, combat_time, parse_time
from killcard import KillCards, combat_style, format_number


BATTLE_COLOR = discord.Color.from_str("#7fb4f7")


def battle_url(report: dict) -> str:
    host = BATTLES_WEB if report["indexed"] else ALBIONBB_WEB
    return f"{host}/{report['id']}"


def count(number: int, singular: str) -> str:
    return f"{format_number(number)} {singular}{'' if number == 1 else 's'}"


async def combat_message(
    event: dict, players: dict[str, str], cards: KillCards
) -> tuple[discord.Embed, discord.File]:
    result, color = combat_style(event, players)
    event_id = event["EventId"]
    killer = discord.utils.escape_markdown(event["Killer"]["Name"])
    victim = discord.utils.escape_markdown(event["Victim"]["Name"])
    embed = discord.Embed(
        title=f"{result.capitalize()} · {killer} → {victim}",
        url=f"{KILLBOARD_WEB}/{event_id}?server=live_us",
        description=f"**{format_number(event['TotalVictimKillFame'])}** de fama PvP",
        color=discord.Color.from_str(color),
        timestamp=combat_time(event),
    )
    embed.set_footer(text=f"Albion Américas · Evento {event_id}")
    filename = f"killbot-{event_id}.png"
    embed.set_image(url=f"attachment://{filename}")
    return embed, discord.File(BytesIO(await cards.build(event)), filename=filename)


def battle_embed(report: dict, players: dict[str, str]) -> discord.Embed:
    started = parse_time(report["start"])
    ended = parse_time(report["end"])
    duration = max(0, int((ended - started).total_seconds()))
    minutes, seconds = divmod(duration, 60)
    lines = [
        f"**{report['total_players']}** participantes · **{report['total_kills']}** kills",
        f"**{format_number(report['total_fame'])}** de fama PvP · **{minutes} min {seconds} s**",
        discord.utils.format_dt(started, "f"),
    ]
    if report["location"]:
        lines.append(discord.utils.escape_markdown(report["location"]))
    if report.get("status") not in (None, "complete"):
        lines.append("Reporte parcial de Albion Battles.")
    elif report.get("timeout") and parse_time(report["timeout"]) > datetime.now(timezone.utc):
        lines.append("Batalla en curso según Gameinfo.")
    embed = discord.Embed(
        title=f"Batalla #{report['id']}",
        url=battle_url(report),
        description="\n".join(lines),
        color=BATTLE_COLOR,
        timestamp=ended,
    )
    for player_id, stats in report["participants"].items():
        if player_id not in players:
            continue
        name = discord.utils.escape_markdown(stats["name"])
        if stats["guild"]:
            name += f" · {discord.utils.escape_markdown(stats['guild'])}"
        values = [count(stats["kills"], "kill"), count(stats["deaths"], "muerte")]
        if "assists" in stats:
            values.append(f"{stats['assists']} asist.")
        values.append(f"{format_number(stats['fame'])} de fama")
        contribution = [
            f"{label} {format_number(stats[key])}"
            for key, label in (("damage", "Daño"), ("healing", "Curación"))
            if key in stats
        ]
        text = " · ".join(values)
        if contribution:
            text += "\n" + " · ".join(contribution)
        embed.add_field(name=name, value=text, inline=False)
    embed.set_footer(text="Américas · Albion Battles" if report["indexed"] else "Américas · Gameinfo")
    return embed

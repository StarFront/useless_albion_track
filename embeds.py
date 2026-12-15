from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO

import discord

from albion import ALBIONBB_WEB, BATTLES_WEB, KILLBOARD_WEB, PLAYER_WEB, combat_time, parse_time
from items_catalog import SLOT_LABELS_ES, format_item_compact, format_item_full, kill_area_label, parse_item_type
from killcard import KillCards, combat_style, format_number
from satire import BattleDiagnosis, CombatDiagnosis, fmt_compact, fmt_int


BATTLE_COLOR = discord.Color.from_str("#7fb4f7")

# Discord ANSI escape sequences for ```ansi code blocks
ANSI_RESET = "\u001b[0m"
ANSI_BOLD = "\u001b[1m"
ANSI_RED = "\u001b[1;31m"
ANSI_GREEN = "\u001b[1;32m"
ANSI_YELLOW = "\u001b[1;33m"
ANSI_BLUE = "\u001b[1;34m"
ANSI_MAGENTA = "\u001b[1;35m"
ANSI_CYAN = "\u001b[1;36m"
ANSI_GRAY = "\u001b[0;37m"


def battle_url(report: dict) -> str:
    host = BATTLES_WEB if report.get("indexed") else ALBIONBB_WEB
    return f"{host}/{report['id']}"


def kill_url(event_id: int) -> str:
    return f"{KILLBOARD_WEB}/{event_id}?server=live_us"


def player_url(player_id: str) -> str:
    return f"{PLAYER_WEB}/{player_id}?server=live_us"


def count(number: int, singular: str) -> str:
    return f"{format_number(number)} {singular}{'' if number == 1 else 's'}"


def ansi_bar(ratio: float, width: int = 12, color: str = ANSI_GREEN) -> str:
    clamped = max(0.0, min(1.0, ratio))
    filled = int(round(clamped * width))
    return f"{color}{'█' * filled}{ANSI_GRAY}{'░' * (width - filled)}{ANSI_RESET}"


def combat_ansi_telemetry(event: dict, diag: CombatDiagnosis) -> str:
    killer = event.get("Killer") or {}
    victim = event.get("Victim") or {}
    k_ip = int(killer.get("AverageItemPower") or 0)
    v_ip = int(victim.get("AverageItemPower") or 0)
    ip_diff = k_ip - v_ip if k_ip and v_ip else 0
    num_p = max(1, int(event.get("NumberOfParticipants") or len(event.get("Participants") or []) or 1))
    fame = int(event.get("TotalVictimKillFame") or 0)
    val = event.get("Valuation") or {}
    loss = int(val.get("total_victim_loss") or 0)
    bag = int(val.get("victim_bag") or 0)
    gold_eq = val.get("gold_equiv")

    k_w = parse_item_type(((killer.get("Equipment") or {}).get("MainHand") or {}).get("Type"))
    v_w = parse_item_type(((victim.get("Equipment") or {}).get("MainHand") or {}).get("Type"))

    score_col = ANSI_RED if diag.outcome == "death" else ANSI_YELLOW if diag.outcome == "betrayal" else ANSI_GREEN
    diff_col = ANSI_GREEN if ip_diff > 20 else ANSI_RED if ip_diff < -20 else ANSI_CYAN

    lines = [
        f"{ANSI_CYAN}COMBATE {ANSI_RESET} {num_p}v1 · {kill_area_label(event.get('KillArea'))} · Fama {ANSI_YELLOW}{fmt_int(fame)}{ANSI_RESET}",
        f"{ANSI_GREEN}ASESINO {ANSI_RESET} {killer.get('Name', '?'):<16} IP {k_ip or '?':>4} · {k_w.tier_code} {k_w.short_name}",
        f"{ANSI_RED}VÍCTIMA {ANSI_RESET} {victim.get('Name', '?'):<16} IP {v_ip or '?':>4} · {v_w.tier_code} {v_w.short_name} {diff_col}({ip_diff:+d} IP){ANSI_RESET}",
    ]
    if loss > 0:
        gold_str = f" (≈ {gold_eq} oro)" if gold_eq else ""
        bag_str = f" · Mochila {fmt_compact(bag)}" if bag > 0 else ""
        lines.append(f"{ANSI_YELLOW}SILVER  {ANSI_RESET} Pérdida ~{fmt_compact(loss)}{bag_str}{gold_str}")
    short_meter = (
        "HUMILLACIÓN"
        if diag.outcome == "death"
        else "DRAMA"
        if diag.outcome == "betrayal"
        else "RESPETO"
    )
    lines.append(
        f"{score_col}{short_meter:<11}{ANSI_RESET} {ansi_bar(diag.meh_score / 100, 14, score_col)} {score_col}{diag.meh_score}/100{ANSI_RESET}"
    )
    return "```ansi\n" + "\n".join(lines) + "\n```"


def battle_ansi_squad(report: dict, players: dict[str, str], diag: BattleDiagnosis) -> str:
    tracked = [(pid, st) for pid, st in (report.get("participants") or {}).items() if pid in players]
    if not tracked:
        return "```ansi\n" + f"{ANSI_GRAY}Ningún jugador seguido apareció en esta batalla.{ANSI_RESET}\n```"
    tracked.sort(
        key=lambda kv: (kv[1].get("kills", 0), kv[1].get("damage", 0) + kv[1].get("healing", 0)),
        reverse=True,
    )
    lines = [f"{ANSI_CYAN}{'JUGADOR':<14} {'ROL':<7} {'K/D/A':<9} {'DAÑO':>8} {'CURA':>8}  ESTADO{ANSI_RESET}"]
    for pid, st in tracked[:12]:
        badge = diag.player_badges.get(pid, "EN FILAS")
        col = ANSI_YELLOW if badge == "TURISTA 0/0/0" else ANSI_GREEN if badge in ("MVP ESCUADRÓN", "SANTO HEALER") else ANSI_RED if badge == "BOLSA DE FAMA" else ANSI_GRAY
        role = (st.get("role") or "-")[:7]
        kda = f"{st['kills']}/{st['deaths']}/{st.get('assists', 0)}"
        dmg = fmt_compact(st.get("damage") or 0)
        heal = fmt_compact(st.get("healing") or 0)
        lines.append(f"{col}{st['name'][:14]:<14}{ANSI_RESET} {role:<7} {kda:<9} {dmg:>8} {heal:>8}  {col}{badge}{ANSI_RESET}")
    return "```ansi\n" + "\n".join(lines) + "\n```"


def format_gear_autopsy(fighter: dict, item_prices: dict[str, int]) -> str:
    equip = fighter.get("Equipment") or {}
    if not equip:
        return "_Sin equipo registrado._"
    lines = []
    for slot in ("MainHand", "OffHand", "Head", "Armor", "Shoes", "Cape", "Mount", "Bag", "Potion", "Food"):
        item = equip.get(slot)
        if not item:
            continue
        itype = item["Type"]
        q = max(1, min(5, int(item.get("Quality") or 1)))
        qty = max(1, int(item.get("Count") or 1))
        price = item_prices.get(f"{itype}|{q}", 0) * qty
        price_str = f" — `{fmt_compact(price)}`" if price > 0 else ""
        label = SLOT_LABELS_ES.get(slot, slot)
        lines.append(f"• **{label}:** {format_item_full(itype, q, qty)}{price_str}")
    return "\n".join(lines)


def format_participants_ansi(event: dict) -> str:
    parts = event.get("Participants") or []
    if not parts:
        return "```ansi\n" + f"{ANSI_GRAY}Sin desglose de participantes disponible.{ANSI_RESET}\n```"
    total_dmg = max(1, sum(int(p.get("DamageDone") or 0) for p in parts))
    lines = [f"{ANSI_CYAN}{'ACTOR':<15} {'IP':>4} {'DAÑO':>7} {'%':>4} {'CURA':>7}  ARMA{ANSI_RESET}"]
    for idx, actor in enumerate(parts[:10]):
        dmg = int(actor.get("DamageDone") or 0)
        heal = int(actor.get("SupportHealingDone") or 0)
        pct = round(dmg * 100 / total_dmg)
        w = parse_item_type(actor.get("Weapon"))
        col = ANSI_GREEN if idx == 0 else ANSI_YELLOW if heal > 0 else ANSI_GRAY
        lines.append(
            f"{col}{actor.get('Name', '?')[:15]:<15}{ANSI_RESET} {int(actor.get('AverageItemPower') or 0):>4} "
            f"{fmt_compact(dmg):>7} {pct:>3}% {fmt_compact(heal):>7}  {w.short_name[:18]}"
        )
    return "```ansi\n" + "\n".join(lines) + "\n```"


def format_battle_guilds_ansi(report: dict) -> str:
    guilds = report.get("guilds") or []
    if not guilds:
        return "```ansi\n" + f"{ANSI_GRAY}Sin tabla de gremios en esta fuente.{ANSI_RESET}\n```"
    lines = [f"{ANSI_YELLOW}{'GREMIO':<20} {'JUG':>4} {'IP':>4} {'K/D':>8} {'DAÑO':>8} {'FAMA':>8}{ANSI_RESET}"]
    for idx, g in enumerate(guilds[:12]):
        col = ANSI_GREEN if idx == 0 else ANSI_CYAN if idx == 1 else ANSI_GRAY
        gname = f"[{g['alliance']}] {g['name']}" if g.get("alliance") else g["name"]
        kd = f"{g['kills']}/{g['deaths']}"
        lines.append(
            f"{col}{gname[:20]:<20}{ANSI_RESET} {g['players']:>4} {g.get('avg_ip') or 0:>4} "
            f"{kd:>8} {fmt_compact(g.get('damage') or 0):>8} {fmt_compact(g.get('fame') or 0):>8}"
        )
    return "```ansi\n" + "\n".join(lines) + "\n```"


def build_battle_dossier_markdown(report: dict, players: dict[str, str], diag: BattleDiagnosis) -> bytes:
    started = parse_time(report["start"])
    ended = parse_time(report["end"])
    duration = max(0, int((ended - started).total_seconds()))
    mins, secs = divmod(duration, 60)
    lines = [
        f"# Expediente Forense — Batalla #{report['id']}",
        "",
        f"- **Fuente:** {'Albion Battles' if report.get('indexed') else 'Gameinfo'} ({battle_url(report)})",
        f"- **Inicio UTC:** {started.isoformat()}",
        f"- **Duración:** {mins}m {secs:02d}s",
        f"- **Combatientes:** {report['total_players']} | **Bajas:** {report['total_kills']} | **Fama PvP:** {fmt_int(report['total_fame'])}",
        f"- **Veredicto Botmeh:** {diag.stamp} — {diag.card_quote}",
        "",
        "## Escuadrón Seguido",
        "",
        "| Jugador | Gremio | Rol | IP | Kills | Muertes | Asist. | Daño | Curación | Fama | Dictamen |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for pid, st in (report.get("participants") or {}).items():
        if pid not in players:
            continue
        badge = diag.player_badges.get(pid, "EN FILAS")
        lines.append(
            f"| {st['name']} | {st.get('guild') or '—'} | {st.get('role') or '—'} | {st.get('ip') or '—'} | "
            f"{st['kills']} | {st['deaths']} | {st.get('assists', 0)} | {fmt_int(st.get('damage', 0))} | "
            f"{fmt_int(st.get('healing', 0))} | {fmt_int(st['fame'])} | {badge} |"
        )

    if report.get("guilds"):
        lines.extend(
            [
                "",
                "## Gremios Participantes",
                "",
                "| Gremio | Alianza | Jugadores | IP Medio | Kills | Muertes | Daño | Curación | Fama |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for g in report["guilds"]:
            lines.append(
                f"| {g['name']} | {g.get('alliance') or '—'} | {g['players']} | {g.get('avg_ip') or '—'} | "
                f"{g['kills']} | {g['deaths']} | {fmt_int(g.get('damage', 0))} | {fmt_int(g.get('healing', 0))} | {fmt_int(g['fame'])} |"
            )

    if report.get("highlights"):
        lines.extend(["", "## Eventos Notables del Escuadrón", ""])
        for h in report["highlights"]:
            lines.append(f"- **{h['killer']}** → **{h['victim']}** ({fmt_int(h['fame'])} fama · Evento #{h['id']})")

    return ("\n".join(lines) + "\n").encode("utf-8")


# Backwards-compatible legacy builders kept for tests / fallback paths
async def combat_message(
    event: dict, players: dict[str, str], cards: KillCards
) -> tuple[discord.Embed, discord.File]:
    result, color = combat_style(event, players)
    event_id = event["EventId"]
    killer = discord.utils.escape_markdown(event["Killer"]["Name"])
    victim = discord.utils.escape_markdown(event["Victim"]["Name"])
    embed = discord.Embed(
        title=f"{result.capitalize()} · {killer} → {victim}",
        url=kill_url(event_id),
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

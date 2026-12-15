from __future__ import annotations

import asyncio
import math
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from albion import AlbionClient, combat_time, parse_time
from items_catalog import (
    kill_area_label,
    parse_item_type,
)
from satire import (
    BattleDiagnosis,
    CombatDiagnosis,
    DuelDiagnosis,
    ProfileDiagnosis,
    diagnose_battle,
    diagnose_combat,
    fmt_compact,
    fmt_int,
)


SLOTS = (
    ("Bag", "Bolsa", 0, 0),
    ("Head", "Cabeza", 1, 0),
    ("Cape", "Capa", 2, 0),
    ("MainHand", "Arma", 0, 1),
    ("Armor", "Pecho", 1, 1),
    ("OffHand", "Secundaria", 2, 1),
    ("Potion", "Poción", 0, 2),
    ("Shoes", "Botas", 1, 2),
    ("Food", "Comida", 2, 2),
    ("Mount", "Montura", 1, 3),
)

INK = "#f1f5f9"
SUBTLE = "#cbd5e1"
MUTED = "#7c8ba1"
BG_DARK = "#0b0f17"
SURFACE = (17, 23, 34, 224)
SURFACE_ELEV = (23, 31, 45, 200)
EMPTY_SLOT = (23, 31, 45, 135)
TRACK_BG = "#1b2434"
DIVIDER = (255, 255, 255, 18)

GREEN = "#34d399"
RED = "#fb7185"
GOLD = "#f5b841"
CYAN = "#38bdf8"
VIOLET = "#a78bfa"
ORANGE = "#fb923c"

ROLE_COLORS: dict[str, str] = {
    "tank": "#60a5fa",
    "healer": "#34d399",
    "melee": "#fb7185",
    "ranged": "#f5b841",
    "support": "#a78bfa",
    "battlemount": "#fb923c",
}
ROLE_LABELS_ES: dict[str, str] = {
    "tank": "Tanque",
    "healer": "Healer",
    "melee": "Melee",
    "ranged": "Ranged",
    "support": "Soporte",
    "battlemount": "Montura",
}
SERIES_PALETTE = ("#38bdf8", "#34d399", "#fb7185", "#f5b841", "#a78bfa", "#fb923c")
PVE_ZONE_COLORS: dict[str, str] = {
    "Avalon": "#f5b841",
    "Outlands": "#fb7185",
    "Mists": "#38bdf8",
    "Hellgate": "#fb923c",
    "Corrupted": "#a78bfa",
    "Royal": "#34d399",
}


def hex_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha


@lru_cache(maxsize=48)
def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    files = (
        ("DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf")
        if bold
        else ("DejaVuSans.ttf", "segoeui.ttf", "arial.ttf")
    )
    for filename in files:
        try:
            return ImageFont.truetype(filename, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def fit(text: str, width: int, typeface: ImageFont.FreeTypeFont) -> str:
    if not text:
        return ""
    if typeface.getlength(text) <= width:
        return text
    while text and typeface.getlength(text + "…") > width:
        text = text[:-1]
    return text + "…"


def equipment_key(item: dict) -> tuple[str, int]:
    return item["Type"], max(1, min(5, int(item.get("Quality") or 1)))


def _create_backdrop(background: Path, size: tuple[int, int]) -> Image.Image:
    w, h = size
    with Image.open(background) as opened:
        photo = opened.convert("RGB")
    fitted = ImageOps.fit(photo, (w, h), method=Image.Resampling.LANCZOS)
    blurred = fitted.filter(ImageFilter.GaussianBlur(radius=18))
    return Image.blend(blurred, Image.new("RGB", (w, h), BG_DARK), 0.90).convert("RGBA")


def _surface(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 16,
    fill: tuple[int, int, int, int] = SURFACE,
) -> None:
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rounded_rectangle(box, radius=radius, fill=fill)
    canvas.alpha_composite(overlay)


def _chip(
    canvas: Image.Image,
    x: int,
    y: int,
    text: str,
    *,
    bg: tuple[int, int, int, int],
    fg: str = INK,
    size: int = 12,
    bold: bool = True,
    pad_x: int = 11,
    height: int = 24,
    anchor: str = "lm",
) -> int:
    tf = font(size, bold)
    tw = int(math.ceil(tf.getlength(text)))
    pw = tw + pad_x * 2
    if anchor == "rm":
        x0, x1 = x - pw, x
    elif anchor == "mm":
        x0, x1 = x - pw // 2, x + pw // 2
    else:
        x0, x1 = x, x + pw
    y0, y1 = y - height // 2, y + height // 2
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rounded_rectangle((x0, y0, x1, y1), radius=height // 2, fill=bg)
    d.text(((x0 + x1) // 2, (y0 + y1) // 2), text, font=tf, fill=fg, anchor="mm")
    canvas.alpha_composite(overlay)
    return pw


def _paste_cat_portrait(
    canvas: Image.Image,
    background: Path,
    box: tuple[int, int, int, int],
    *,
    radius: int = 16,
    accent: str = GOLD,
    stamp: str | None = None,
) -> None:
    x0, y0, x1, y1 = box
    pw, ph = x1 - x0, y1 - y0
    with Image.open(background) as opened:
        photo = opened.convert("RGBA")
    portrait = ImageOps.fit(photo, (pw, ph), method=Image.Resampling.LANCZOS)

    if stamp:
        vig = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        vd = ImageDraw.Draw(vig)
        fade_h = min(96, ph // 2)
        for row in range(fade_h):
            alpha = int((row / fade_h) ** 1.7 * 215)
            vd.line((0, ph - fade_h + row, pw, ph - fade_h + row), fill=(9, 13, 20, alpha))
        portrait = Image.alpha_composite(portrait, vig)

    mask = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=radius, fill=255)
    canvas.paste(portrait, (x0, y0), mask)

    if stamp:
        _chip(
            canvas,
            (x0 + x1) // 2,
            y1 - 22,
            stamp.upper(),
            bg=hex_rgba(accent, 235),
            fg="#0b0f17",
            size=12,
            bold=True,
            pad_x=14,
            height=26,
            anchor="mm",
        )


def _paste_cat_circle(canvas: Image.Image, background: Path, cx: int, cy: int, diameter: int) -> None:
    scale = 2
    hi = diameter * scale
    with Image.open(background) as opened:
        photo = opened.convert("RGBA")
    w, h = photo.size
    crop_h = min(h, int(w * 1.1))
    cropped = photo.crop((0, int(h * 0.03), w, min(h, int(h * 0.03) + crop_h)))
    face = ImageOps.fit(cropped, (hi, hi), method=Image.Resampling.LANCZOS)
    mask = Image.new("L", (hi, hi), 0)
    ImageDraw.Draw(mask).ellipse((2, 2, hi - 3, hi - 3), fill=255)
    badge = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    badge.paste(face, (0, 0), mask)
    smooth = badge.resize((diameter, diameter), Image.Resampling.LANCZOS)
    canvas.alpha_composite(smooth, (cx - diameter // 2, cy - diameter // 2))


def _draw_item_tile(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    item: dict | None,
    label: str,
    icons: dict[tuple[str, int], bytes | None],
    *,
    sub_right: str | None = None,
    show_pad: bool = False,
) -> None:
    spec = parse_item_type(item.get("Type") if item else None)
    icon_bytes = icons.get(equipment_key(item)) if item else None
    icon_size = min(w - 8, h - 18, 78)
    drawn_icon = False

    if show_pad or not item:
        _surface(canvas, (x + 4, y + 2, x + w - 4, y + h - 16), radius=10, fill=EMPTY_SLOT)

    if icon_bytes:
        try:
            with Image.open(BytesIO(icon_bytes)) as opened:
                tile = opened.convert("RGBA").resize((icon_size, icon_size), Image.Resampling.LANCZOS)
            ix = x + (w - icon_size) // 2
            iy = y + max(0, (h - 16 - icon_size) // 2)
            canvas.alpha_composite(tile, (ix, iy))
            drawn_icon = True
        except OSError:
            drawn_icon = False

    draw = ImageDraw.Draw(canvas)
    if not drawn_icon:
        if item and not show_pad:
            _surface(canvas, (x + 6, y + 2, x + w - 6, y + h - 18), radius=10, fill=EMPTY_SLOT)
        fallback = spec.tier_code if item else "—"
        draw.text((x + w // 2, y + (h - 16) // 2), fallback, font=font(15, True), fill=MUTED, anchor="mm")

    if item and sub_right:
        tw = int(font(10, True).getlength(sub_right)) + 10
        rx1 = x + w - 8
        rx0 = rx1 - tw
        ry1 = y + h - 20
        ry0 = ry1 - 16
        _surface(canvas, (rx0, ry0, rx1, ry1), radius=5, fill=(9, 13, 20, 220))
        draw.text(((rx0 + rx1) // 2, (ry0 + ry1) // 2), sub_right, font=font(10, True), fill=GOLD, anchor="mm")

    draw.text((x + w // 2, y + h - 7), fit(label, w - 6, font(11)), font=font(11), fill=MUTED if not item else SUBTLE, anchor="mm")


def _draw_fighter_panel(
    canvas: Image.Image,
    x: int,
    y: int,
    caption: str,
    accent: str,
    fighter: dict,
    icons: dict[tuple[str, int], bytes | None],
    *,
    ip_diff: int = 0,
    silver_value: int = 0,
) -> None:
    pw, ph = 392, 572
    _surface(canvas, (x, y, x + pw, y + ph), radius=18)
    draw = ImageDraw.Draw(canvas)

    draw.text((x + 24, y + 26), caption, font=font(12, True), fill=accent, anchor="lm")
    if silver_value > 0:
        draw.text((x + pw - 24, y + 26), f"~{fmt_compact(silver_value)} silver", font=font(12, True), fill=GOLD, anchor="rm")

    draw.text(
        (x + 24, y + 58),
        fit(fighter.get("Name") or "Desconocido", 344, font(29, True)),
        font=font(29, True),
        fill=INK,
        anchor="lm",
    )

    guild = fighter.get("GuildName") or "Sin gremio"
    ally = fighter.get("AllianceName")
    guild_line = f"[{ally}] {guild}" if ally else guild
    draw.text((x + 24, y + 90), fit(guild_line, 215, font(13)), font=font(13), fill=MUTED, anchor="lm")

    ip = int(fighter.get("AverageItemPower") or 0)
    if ip:
        diff_txt = f" ({ip_diff:+d})" if ip_diff and abs(ip_diff) >= 15 else ""
        ip_fg = GREEN if ip_diff >= 40 else RED if ip_diff <= -40 else SUBTLE
        draw.text((x + pw - 24, y + 90), f"IP {ip}{diff_txt}", font=font(13, True), fill=ip_fg, anchor="rm")

    mh = ((fighter.get("Equipment") or {}).get("MainHand") or {}).get("Type")
    if mh:
        spec = parse_item_type(mh)
        draw.text(
            (x + 24, y + 114),
            fit(f"{spec.tier_code} {spec.short_name}", 344, font(12, True)),
            font=font(12, True),
            fill=SUBTLE,
            anchor="lm",
        )

    line_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(line_layer).line((x + 24, y + 134, x + pw - 24, y + 134), fill=DIVIDER, width=1)
    canvas.alpha_composite(line_layer)

    tile_w, tile_h = 108, 96
    gap_x, gap_y = 10, 8
    start_x = x + 24
    start_y = y + 148
    equip = fighter.get("Equipment") or {}
    for slot, label, col, row in SLOTS:
        sx = start_x + col * (tile_w + gap_x)
        sy = start_y + row * (tile_h + gap_y)
        item = equip.get(slot)
        qty = int((item or {}).get("Count") or 1)
        sub = f"×{qty}" if qty > 1 else None
        _draw_item_tile(canvas, sx, sy, tile_w, tile_h, item, label, icons, sub_right=sub)


def render_combat_card(
    event: dict,
    players: dict[str, str],
    background: Path,
    icons: dict[tuple[str, int], bytes | None],
    diagnosis: CombatDiagnosis | None = None,
) -> bytes:
    diag = diagnosis or diagnose_combat(event, players)
    w, h = 1280, 736
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    # Clean typographic header (zero pills/borders)
    area_txt = f"ALBION AMÉRICAS · {kill_area_label(event.get('KillArea')).upper()}"
    draw.text((32, 38), area_txt, font=font(12, True), fill=MUTED, anchor="lm")
    draw.text((w // 2, 38), fit(diag.title, 480, font(34, True)), font=font(34, True), fill=diag.accent_hex, anchor="mm")
    ts = combat_time(event).strftime("%d/%m %H:%M UTC")
    draw.text((w - 32, 38), f"#{event['EventId']} · {ts}", font=font(12), fill=MUTED, anchor="rm")

    killer = event.get("Killer") or {}
    victim = event.get("Victim") or {}
    k_ip = int(killer.get("AverageItemPower") or 0)
    v_ip = int(victim.get("AverageItemPower") or 0)
    ip_diff = (k_ip - v_ip) if (k_ip and v_ip) else 0
    valuation = event.get("Valuation") or {}

    _draw_fighter_panel(
        canvas,
        32,
        76,
        "ASESINO",
        GREEN,
        killer,
        icons,
        ip_diff=ip_diff,
        silver_value=int(valuation.get("killer_gear") or 0),
    )
    _draw_fighter_panel(
        canvas,
        w - 32 - 392,
        76,
        "VÍCTIMA",
        RED,
        victim,
        icons,
        ip_diff=-ip_diff,
        silver_value=int(valuation.get("victim_gear") or 0),
    )

    # Center Column: Clean borderless portrait + ONE single unified stats surface
    cx0, cx1 = 446, 834
    _paste_cat_portrait(canvas, background, (cx0 + 24, 76, cx1 - 24, 378), radius=16, accent=diag.accent_hex, stamp=diag.stamp)

    _surface(canvas, (cx0, 396, cx1, 648), radius=18)
    mid_x = (cx0 + cx1) // 2

    # Two clean typographic KPI columns inside the single surface
    col1_x = cx0 + (cx1 - cx0) // 4
    col2_x = cx1 - (cx1 - cx0) // 4
    draw.text((col1_x, 422), "FAMA PvP", font=font(11, True), fill=MUTED, anchor="mm")
    draw.text((col1_x, 452), fmt_int(int(event.get("TotalVictimKillFame") or 0)), font=font(24, True), fill=INK, anchor="mm")

    div_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(div_layer)
    dd.line((mid_x, 414, mid_x, 474), fill=DIVIDER, width=1)
    dd.line((cx0 + 22, 492, cx1 - 22, 492), fill=DIVIDER, width=1)
    canvas.alpha_composite(div_layer)

    total_loss = int(valuation.get("total_victim_loss") or 0)
    gold_eq = valuation.get("gold_equiv")
    if total_loss > 0:
        draw.text((col2_x, 422), "BOTÍN + SET", font=font(11, True), fill=MUTED, anchor="mm")
        draw.text((col2_x, 450), f"~{fmt_compact(total_loss)}", font=font(24, True), fill=GOLD, anchor="mm")
        if gold_eq:
            draw.text((col2_x, 472), f"≈ {gold_eq} oro", font=font(11), fill=MUTED, anchor="mm")
    else:
        num_p = max(1, int(event.get("NumberOfParticipants") or len(event.get("Participants") or []) or 1))
        draw.text((col2_x, 422), "FORMATO", font=font(11, True), fill=MUTED, anchor="mm")
        draw.text((col2_x, 452), f"{num_p} vs 1", font=font(24, True), fill=diag.accent_hex, anchor="mm")

    # Minimal Damage Share track
    parts = sorted(event.get("Participants") or [], key=lambda p: int(p.get("DamageDone") or 0), reverse=True)
    num_p = max(1, int(event.get("NumberOfParticipants") or len(parts) or 1))
    bx0, bx1 = cx0 + 22, cx1 - 22
    bw = bx1 - bx0
    draw.text((bx0, 512), f"DAÑO · {num_p} PARTICIPANTE{'S' if num_p != 1 else ''}", font=font(10, True), fill=MUTED, anchor="lm")
    draw.rounded_rectangle((bx0, 526, bx1, 534), radius=4, fill=TRACK_BG)
    total_dmg = sum(int(p.get("DamageDone") or 0) for p in parts)
    if parts and total_dmg > 0:
        cur_x = bx0
        legend_bits = []
        for idx, actor in enumerate(parts[:4]):
            dmg = int(actor.get("DamageDone") or 0)
            if dmg <= 0 or cur_x >= bx1:
                continue
            share = dmg / total_dmg
            seg_w = max(6, int(bw * share))
            end_x = min(bx1, cur_x + seg_w) if idx < len(parts[:4]) - 1 else bx1
            if end_x <= cur_x:
                break
            draw.rounded_rectangle((cur_x, 526, end_x, 534), radius=4, fill=SERIES_PALETTE[idx % len(SERIES_PALETTE)])
            legend_bits.append(f"{actor.get('Name', '?')[:11]} {round(share * 100)}%")
            cur_x = end_x + 2
        draw.text((bx0, 550), fit(" · ".join(legend_bits), bw, font(11)), font=font(11), fill=SUBTLE, anchor="lm")
    else:
        draw.rounded_rectangle((bx0, 526, bx1, 534), radius=4, fill=GREEN if num_p == 1 else CYAN)
        fallback_lbl = (
            f"{killer.get('Name', 'Asesino')} 100% · Duelo 1v1"
            if num_p == 1
            else f"{killer.get('Name', 'Asesino')} + {num_p - 1} más · {num_p}v1"
        )
        draw.text((bx0, 550), fit(fallback_lbl, bw, font(11)), font=font(11), fill=SUBTLE, anchor="lm")

    # Minimal Respect / Humiliation track
    draw.text((bx0, 588), diag.meh_label, font=font(10, True), fill=MUTED, anchor="lm")
    draw.text((bx1, 588), f"{diag.meh_score}/100", font=font(12, True), fill=diag.accent_hex, anchor="rm")
    draw.rounded_rectangle((bx0, 604, bx1, 612), radius=4, fill=TRACK_BG)
    fill_w = max(10, int(bw * (diag.meh_score / 100)))
    draw.rounded_rectangle((bx0, 604, bx0 + fill_w, 612), radius=4, fill=diag.accent_hex)

    # Open editorial footer quote (no box cage!)
    draw.rounded_rectangle((32, 678, 36, 706), radius=2, fill=diag.accent_hex)
    draw.text(
        (50, 692),
        fit(diag.card_quote, w - 96, font(17, True)),
        font=font(17, True),
        fill=INK,
        anchor="lm",
    )

    buffer = BytesIO()
    canvas.convert("RGB").save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_loot_board(
    event: dict,
    valuation: dict,
    background: Path,
    icons: dict[tuple[str, int], bytes | None],
) -> bytes:
    victim = event.get("Victim") or {}
    loot = valuation.get("top_loot") or [
        {
            "Type": item["Type"],
            "Quality": int(item.get("Quality") or 1),
            "Count": int(item.get("Count") or 1),
            "total_silver": 0,
        }
        for item in (victim.get("Inventory") or [])[:24]
    ]
    loot = loot[:24]
    cols = 6
    rows = max(1, math.ceil(len(loot) / cols))
    w = 1180
    h = 260 + rows * 120
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    draw.text((36, 36), "AUTOPSIA DE MOCHILA", font=font(12, True), fill=GOLD, anchor="lm")
    draw.text((36, 68), fit(f"Botín perdido por {victim.get('Name', 'Víctima')}", 960, font(28, True)), font=font(28, True), fill=INK, anchor="lm")
    _paste_cat_circle(canvas, background, w - 60, 56, 56)

    # Single unified borderless KPI bar
    _surface(canvas, (36, 102, w - 36, 168), radius=16)
    kpis = [
        ("OBJETOS EN BOLSA", str(len(victim.get("Inventory") or [])), INK),
        ("VALOR MOCHILA", f"~{fmt_compact(valuation.get('victim_bag') or 0)} silver", GOLD),
        ("VALOR EQUIPO", f"~{fmt_compact(valuation.get('victim_gear') or 0)} silver", CYAN),
        (
            "PÉRDIDA TOTAL",
            f"~{fmt_compact(valuation.get('total_victim_loss') or 0)}"
            + (f" ({valuation['gold_equiv']} oro)" if valuation.get("gold_equiv") else ""),
            RED,
        ),
    ]
    kw = (w - 72) // 4
    for idx, (label, val, col) in enumerate(kpis):
        kx = 36 + idx * kw + 22
        draw.text((kx, 122), label, font=font(10, True), fill=MUTED, anchor="lm")
        draw.text((kx, 147), fit(val, kw - 32, font(19, True)), font=font(19, True), fill=col, anchor="lm")

    if not loot:
        _surface(canvas, (36, 186, w - 36, h - 44), radius=16)
        draw.text((w // 2, (186 + h - 44) // 2), "Mochila vacía · Cero botín transportado.", font=font(20, True), fill=MUTED, anchor="mm")
    else:
        tw, th = 176, 108
        gx, gy = 10, 12
        sx0, sy0 = 36, 186
        for idx, item in enumerate(loot):
            col_i = idx % cols
            row_i = idx // cols
            tx = sx0 + col_i * (tw + gx)
            ty = sy0 + row_i * (th + gy)
            spec = parse_item_type(item["Type"])
            qty = int(item.get("Count") or 1)
            val = int(item.get("total_silver") or 0)
            badge = f"~{fmt_compact(val)}" if val > 0 else (f"×{qty}" if qty > 1 else None)
            lbl = f"×{qty} {spec.short_name}" if qty > 1 else spec.short_name
            _draw_item_tile(canvas, tx, ty, tw, th, item, lbl, icons, sub_right=badge, show_pad=True)

    draw.text((36, h - 22), f"Evento #{event.get('EventId')} · Mercado Albion Online Data Project (Américas)", font=font(11), fill=MUTED, anchor="lm")
    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_timeline_chart(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    report: dict,
) -> None:
    x0, y0, x1, y1 = box
    _surface(canvas, box, radius=18)
    draw = ImageDraw.Draw(canvas)
    draw.text((x0 + 22, y0 + 24), "RITMO DE BAJAS EN LA BATALLA", font=font(12, True), fill=MUTED, anchor="lm")

    series = report.get("timeline") or []
    start_dt = parse_time(report["start"])
    end_dt = parse_time(report["end"])
    total_sec = max(1.0, (end_dt - start_dt).total_seconds())

    px0, py0, px1, py1 = x0 + 46, y0 + 52, x1 - 24, y1 - 72
    pw, ph = px1 - px0, py1 - py0

    grid_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid_layer)
    for step in range(5):
        gy = py0 + int(ph * step / 4)
        gd.line((px0, gy, px1, gy), fill=DIVIDER, width=1)
    canvas.alpha_composite(grid_layer)

    parsed_series: list[tuple[str, list[tuple[float, int]]]] = []
    max_y = 1
    for item in series[:5]:
        pts: list[tuple[float, int]] = []
        for raw_ts, val in item.get("points") or []:
            try:
                t = max(0.0, (parse_time(raw_ts) - start_dt).total_seconds())
            except ValueError:
                t = 0.0
            v = int(val or 0)
            pts.append((t, v))
        if pts:
            max_y = max(max_y, max(v for _, v in pts))
            parsed_series.append((item["name"], pts))

    if parsed_series and any(len(pts) >= 2 for _, pts in parsed_series):
        draw.text((px0 - 8, py0), str(max_y), font=font(11), fill=MUTED, anchor="rm")
        draw.text((px0 - 8, (py0 + py1) // 2), str(max_y // 2), font=font(11), fill=MUTED, anchor="rm")
        draw.text((px0 - 8, py1), "0", font=font(11), fill=MUTED, anchor="rm")

        for idx, (sname, pts) in enumerate(parsed_series):
            col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            coords = [(px0, py1)]
            for t, val in pts:
                cx = px0 + int((min(t, total_sec) / total_sec) * pw)
                cy = py1 - int((val / max_y) * (ph - 6))
                coords.append((cx, cy))
            if coords[-1][0] < px1:
                coords.append((px1, coords[-1][1]))
            area = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ImageDraw.Draw(area).polygon(coords + [(px1, py1), (px0, py1)], fill=hex_rgba(col, 32))
            canvas.alpha_composite(area)
            draw.line(coords, fill=col, width=3, joint="curve")

        lx = x0 + 22
        for idx, (sname, pts) in enumerate(parsed_series[:4]):
            col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            lbl = f"{fit(sname, 110, font(11, True))} ({pts[-1][1]})"
            draw.ellipse((lx, y1 - 53, lx + 8, y1 - 45), fill=col)
            draw.text((lx + 14, y1 - 49), lbl, font=font(11, True), fill=SUBTLE, anchor="lm")
            lx += int(font(11, True).getlength(lbl)) + 26
            if lx > x1 - 90:
                break
    else:
        guilds = (report.get("guilds") or [])[:4]
        if guilds:
            max_k = max(1, max(g["kills"] for g in guilds))
            by = py0 + 8
            for idx, g in enumerate(guilds):
                col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
                draw.text((x0 + 22, by + 10), fit(g["name"], 180, font(12, True)), font=font(12, True), fill=INK, anchor="lm")
                bar_x0 = x0 + 210
                bar_w = max(10, int((x1 - 95 - bar_x0) * (g["kills"] / max_k)))
                draw.rounded_rectangle((bar_x0, by + 5, x1 - 95, by + 15), radius=5, fill=TRACK_BG)
                if g["kills"] > 0:
                    draw.rounded_rectangle((bar_x0, by + 5, bar_x0 + bar_w, by + 15), radius=5, fill=col)
                draw.text((x1 - 24, by + 10), f"{g['kills']}K/{g['deaths']}D", font=font(12, True), fill=col, anchor="rm")
                by += 32
        else:
            draw.text(((px0 + px1) // 2, (py0 + py1) // 2), "Sin serie cronológica indexada", font=font(14), fill=MUTED, anchor="mm")

    roles = report.get("roles") or {}
    total_r = sum(roles.values())
    if total_r > 0:
        ry0, ry1 = y1 - 24, y1 - 14
        rx0, rx1 = x0 + 22, x1 - 22
        rw = rx1 - rx0
        draw.rounded_rectangle((rx0, ry0, rx1, ry1), radius=5, fill=TRACK_BG)
        cur_x = rx0
        ordered_roles = sorted(roles.items(), key=lambda kv: -kv[1])
        for idx, (rkey, rcnt) in enumerate(ordered_roles):
            if cur_x >= rx1:
                break
            seg = max(6, int(rw * (rcnt / total_r)))
            end_x = min(rx1, cur_x + seg) if idx < len(ordered_roles) - 1 else rx1
            if end_x <= cur_x:
                break
            draw.rounded_rectangle((cur_x, ry0, end_x, ry1), radius=4, fill=ROLE_COLORS.get(rkey, "#64748b"))
            cur_x = end_x + 2
        role_summary = " · ".join(f"{ROLE_LABELS_ES.get(k, k.title())} {v}" for k, v in ordered_roles[:5])
        draw.text((x0 + 22, y1 - 33), fit(role_summary, rw, font(10, True)), font=font(10, True), fill=MUTED, anchor="lm")


def render_battle_infographic(
    report: dict,
    players: dict[str, str],
    background: Path,
    icons: dict[tuple[str, int], bytes | None],
    diagnosis: BattleDiagnosis | None = None,
) -> bytes:
    diag = diagnosis or diagnose_battle(report, players)
    tracked_items = [(pid, st) for pid, st in (report.get("participants") or {}).items() if pid in players]
    tracked_items.sort(
        key=lambda kv: (kv[1].get("kills", 0), kv[1].get("damage", 0) + kv[1].get("healing", 0), kv[1].get("assists", 0)),
        reverse=True,
    )

    squad_rows = max(1, math.ceil(len(tracked_items) / 2))
    w = 1280
    h = 546 + squad_rows * 110 + 62
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    started = parse_time(report["start"])
    ended = parse_time(report["end"])
    dur_s = max(0, int((ended - started).total_seconds()))
    mins, secs = divmod(dur_s, 60)

    draw.text((32, 34), "SALA DE GUERRA · ALBION AMÉRICAS", font=font(12, True), fill=MUTED, anchor="lm")
    _chip(canvas, w - 32, 34, diag.stamp, bg=hex_rgba(diag.accent_hex, 230), fg="#0b0f17", size=12, height=26, pad_x=14, anchor="rm")
    draw.text(
        (32, 70),
        fit(f"BATALLA #{report['id']}" + (f" · {report['location']}" if report.get("location") else ""), 880, font(30, True)),
        font=font(30, True),
        fill=INK,
        anchor="lm",
    )
    draw.text((w - 32, 70), started.strftime("%d/%m/%Y · %H:%M UTC"), font=font(13), fill=MUTED, anchor="rm")

    # Single unified borderless KPI bar
    _surface(canvas, (32, 102, w - 32, 168), radius=16)
    kpis = [
        ("COMBATIENTES", fmt_int(report["total_players"]), INK),
        ("BAJAS TOTALES", fmt_int(report["total_kills"]), RED),
        ("FAMA PvP TOTAL", fmt_compact(report["total_fame"]), GOLD),
        ("DURACIÓN", f"{mins}m {secs:02d}s", CYAN),
        ("ESCUADRÓN EN ACTA", f"{len(tracked_items)}/{len(players)}", GREEN),
    ]
    kw = (w - 64) // 5
    for idx, (label, val, col) in enumerate(kpis):
        kx = 32 + idx * kw + 22
        draw.text((kx, 122), label, font=font(10, True), fill=MUTED, anchor="lm")
        draw.text((kx, 148), val, font=font(21, True), fill=col, anchor="lm")

    _draw_timeline_chart(canvas, (32, 184, 628, 462), report)

    rx0, ry0, rx1, ry1 = 646, 184, w - 32, 462
    _surface(canvas, (rx0, ry0, rx1, ry1), radius=18)
    draw.text((rx0 + 22, ry0 + 24), "CHOQUE DE GREMIOS Y LÍDERES", font=font(12, True), fill=MUTED, anchor="lm")

    guilds = (report.get("guilds") or [])[:5]
    if guilds:
        max_p = max(1, max(g["players"] for g in guilds))
        gy = ry0 + 50
        for idx, g in enumerate(guilds):
            glabel = f"[{g['alliance']}] {g['name']}" if g.get("alliance") else g["name"]
            draw.text((rx0 + 22, gy + 10), fit(glabel, 235, font(13, True)), font=font(13, True), fill=INK, anchor="lm")
            draw.text((rx0 + 270, gy + 10), f"{g['players']}p", font=font(12, True), fill=SUBTLE, anchor="lm")
            if g.get("avg_ip"):
                draw.text((rx0 + 318, gy + 10), f"IP {g['avg_ip']}", font=font(11), fill=MUTED, anchor="lm")
            draw.text(
                (rx1 - 22, gy + 10),
                f"{g['kills']}K / {g['deaths']}D · {fmt_compact(g['fame'])}",
                font=font(12, True),
                fill=SERIES_PALETTE[idx % len(SERIES_PALETTE)],
                anchor="rm",
            )
            bar_w = max(8, int((rx1 - rx0 - 44) * (g["players"] / max_p)))
            draw.rounded_rectangle((rx0 + 22, gy + 24, rx1 - 22, gy + 29), radius=3, fill=TRACK_BG)
            draw.rounded_rectangle((rx0 + 22, gy + 24, rx0 + 22 + bar_w, gy + 29), radius=3, fill=SERIES_PALETTE[idx % len(SERIES_PALETTE)])
            gy += 36
    else:
        draw.text(((rx0 + rx1) // 2, ry0 + 110), "Sin desglose de gremios en esta fuente", font=font(14), fill=MUTED, anchor="mm")

    leaders = report.get("leaders") or {}
    lead_bits = []
    if leaders.get("damage"):
        lead_bits.append(f"Daño: {leaders['damage']['name']} ({fmt_compact(leaders['damage']['value'])})")
    if leaders.get("healing"):
        lead_bits.append(f"Cura: {leaders['healing']['name']} ({fmt_compact(leaders['healing']['value'])})")
    if leaders.get("most_expensive_death"):
        lead_bits.append(f"Piñata: {leaders['most_expensive_death']['name']} ({fmt_compact(leaders['most_expensive_death']['value'])})")
    if lead_bits:
        draw.text((rx0 + 22, ry1 - 22), fit(" · ".join(lead_bits), rx1 - rx0 - 44, font(11, True)), font=font(11, True), fill=SUBTLE, anchor="lm")

    draw.text((32, 488), "ESCUADRÓN EN EL REPORTE", font=font(12, True), fill=MUTED, anchor="lm")
    if not tracked_items:
        _surface(canvas, (32, 508, w - 32, 598), radius=16)
        draw.text((w // 2, 553), "Ningún jugador seguido figura en este reporte.", font=font(17, True), fill=MUTED, anchor="mm")
    else:
        cw = (w - 64 - 16) // 2
        ch = 98
        max_dmg = max(1, max((st.get("damage") or 0) for _, st in tracked_items))
        max_heal = max(1, max((st.get("healing") or 0) for _, st in tracked_items))
        for idx, (pid, st) in enumerate(tracked_items):
            col_i = idx % 2
            row_i = idx // 2
            cx = 32 + col_i * (cw + 16)
            cy = 508 + row_i * (ch + 12)
            badge = diag.player_badges.get(pid, "EN FILAS")
            is_tourist = badge == "TURISTA 0/0/0"
            b_col = GOLD if is_tourist else GREEN if badge in ("MVP ESCUADRÓN", "SANTO HEALER") else RED if badge == "BOLSA DE FAMA" else CYAN
            _surface(canvas, (cx, cy, cx + cw, cy + ch), radius=16)

            weapon_type = st.get("weapon")
            weapon_item = {"Type": weapon_type, "Quality": 1} if weapon_type else None
            _draw_item_tile(
                canvas,
                cx + 10,
                cy + 8,
                76,
                84,
                weapon_item,
                ROLE_LABELS_ES.get((st.get("role") or "").lower(), "Rol"),
                icons,
            )

            tx = cx + 98
            draw.text((tx, cy + 23), fit(st["name"], 240, font(19, True)), font=font(19, True), fill=INK, anchor="lm")
            _chip(canvas, cx + cw - 16, cy + 23, badge, bg=hex_rgba(b_col, 38), fg=b_col, size=10, height=22, pad_x=10, anchor="rm")

            sub_bits = []
            if st.get("guild"):
                sub_bits.append(st["guild"])
            if st.get("ip"):
                sub_bits.append(f"IP {st['ip']}")
            if weapon_type:
                sub_bits.append(parse_item_type(weapon_type).short_name)
            draw.text((tx, cy + 46), fit(" · ".join(sub_bits) or "Sin gremio", cw - 116, font(12)), font=font(12), fill=MUTED, anchor="lm")

            kda = f"{st['kills']}K · {st['deaths']}D · {st.get('assists', 0)}A · {fmt_compact(st['fame'])} fama"
            draw.text((tx, cy + 69), kda, font=font(12, True), fill=SUBTLE, anchor="lm")

            dmg = int(st.get("damage") or 0)
            heal = int(st.get("healing") or 0)
            draw.text(
                (cx + cw - 16, cy + 69),
                f"Daño {fmt_compact(dmg)} · Cura {fmt_compact(heal)}",
                font=font(12, True),
                fill=ORANGE if dmg >= heal else GREEN,
                anchor="rm",
            )

            bx0, bx1 = tx, cx + cw - 16
            draw.rounded_rectangle((bx0, cy + 83, bx1, cy + 88), radius=3, fill=TRACK_BG)
            if heal > dmg and heal > 0:
                fw = max(8, int((bx1 - bx0) * (heal / max_heal)))
                draw.rounded_rectangle((bx0, cy + 83, bx0 + fw, cy + 88), radius=3, fill=GREEN)
            elif dmg > 0:
                fw = max(8, int((bx1 - bx0) * (dmg / max_dmg)))
                draw.rounded_rectangle((bx0, cy + 83, bx0 + fw, cy + 88), radius=3, fill=ORANGE)

    # Open editorial footer quote
    fy = h - 34
    _paste_cat_circle(canvas, background, 50, fy, 36)
    draw.text((80, fy), fit(diag.card_quote, w - 120, font(16, True)), font=font(16, True), fill=INK, anchor="lm")

    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_radial_gauge(
    canvas: Image.Image,
    cx: int,
    cy: int,
    radius: int,
    value: float,
    max_val: float,
    color: str,
    title: str,
    big_text: str,
    sub_text: str,
) -> None:
    scale = 2
    s = (radius * 2 + 24) * scale
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pad = 12 * scale
    bbox = (pad, pad, s - pad, s - pad)
    width = 12 * scale
    d.arc(bbox, start=135, end=405, fill=hex_rgba(TRACK_BG, 255), width=width)
    frac = max(0.03, min(1.0, value / max_val))
    d.arc(bbox, start=135, end=135 + int(270 * frac), fill=hex_rgba(color, 255), width=width)
    down = layer.resize((s // scale, s // scale), Image.Resampling.LANCZOS)
    canvas.alpha_composite(down, (cx - down.width // 2, cy - down.height // 2))

    draw = ImageDraw.Draw(canvas)
    draw.text((cx, cy - 22), title, font=font(10, True), fill=MUTED, anchor="mm")
    draw.text((cx, cy + 4), big_text, font=font(30, True), fill=color, anchor="mm")
    draw.text((cx, cy + 32), sub_text, font=font(11), fill=SUBTLE, anchor="mm")


def render_dossier_card(
    profile: dict,
    diagnosis: ProfileDiagnosis,
    background: Path,
    icons: dict[tuple[str, int], bytes | None],
    *,
    battle_summary: dict | None = None,
    recent_weapons: list[str] | None = None,
) -> bytes:
    w, h = 1240, 742
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    # Clean borderless Identity Hero
    _surface(canvas, (32, 26, w - 32, 170), radius=18)
    _paste_cat_circle(canvas, background, 98, 98, 92)

    guild = profile.get("guild") or "Sin gremio (Ronin)"
    ally = profile.get("alliance")
    guild_txt = f"[{ally}] {guild}" if ally else guild
    draw.text((164, 58), fit(profile["name"], 520, font(36, True)), font=font(36, True), fill=INK, anchor="lm")
    draw.text((164, 94), fit(f"{guild_txt} · Albion Américas", 560, font(14)), font=font(14), fill=MUTED, anchor="lm")

    bx = 164
    bx += _chip(
        canvas,
        bx,
        132,
        diagnosis.archetype.upper(),
        bg=hex_rgba(diagnosis.accent_hex, 230),
        fg="#0b0f17",
        size=11,
        height=24,
        pad_x=12,
        anchor="lm",
    ) + 8
    for badge in diagnosis.badges[:3]:
        if bx > w - 320:
            break
        bx += _chip(
            canvas,
            bx,
            132,
            badge,
            bg=SURFACE_ELEV,
            fg=SUBTLE,
            size=11,
            bold=False,
            height=24,
            pad_x=10,
            anchor="lm",
        ) + 8

    # Left Column: Gauge + 30d ZvZ
    _surface(canvas, (32, 186, 412, 658), radius=18)
    draw.text((222, 214), "RATIO PvP HISTÓRICO", font=font(11, True), fill=MUTED, anchor="mm")
    ratio = float(profile.get("fame_ratio") or 0)
    gauge_col = GREEN if ratio >= 1.5 else GOLD if ratio >= 1.0 else RED
    _draw_radial_gauge(
        canvas,
        222,
        336,
        84,
        ratio,
        2.5,
        gauge_col,
        "FAME RATIO",
        f"{ratio:.2f}",
        f"{fmt_compact(profile['kill_fame'])} / {fmt_compact(profile['death_fame'])}",
    )

    div = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(div).line((56, 448, 388, 448), fill=DIVIDER, width=1)
    canvas.alpha_composite(div)

    draw.text((56, 474), "ZvZ ÚLTIMOS 30 DÍAS", font=font(11, True), fill=MUTED, anchor="lm")
    if battle_summary and battle_summary.get("battles", 0) > 0:
        stats_grid = [
            ("Batallas", str(battle_summary["battles"]), INK),
            ("K / D / A", f"{battle_summary['kills']}/{battle_summary['deaths']}/{battle_summary['assists']}", GREEN),
            ("Daño total", fmt_compact(battle_summary["damage"]), ORANGE),
            ("Curación", fmt_compact(battle_summary["healing"]), CYAN),
            ("IP Medio", str(battle_summary["avg_ip"] or "—"), SUBTLE),
            ("Modo Turista", f"{battle_summary['tourist_battles']}×", GOLD if battle_summary["tourist_battles"] else MUTED),
        ]
        for idx, (k, v, c) in enumerate(stats_grid):
            gx = 56 + (idx % 2) * 172
            gy = 504 + (idx // 2) * 48
            draw.text((gx, gy), k, font=font(11), fill=MUTED, anchor="lm")
            draw.text((gx, gy + 20), v, font=font(18, True), fill=c, anchor="lm")
    else:
        draw.text((222, 554), "Sin batallas grandes (20+p)\nen los últimos 30 días.", font=font(14), fill=MUTED, anchor="mm", align="center")

    # Right Upper: Career Fame Bars
    _surface(canvas, (430, 186, w - 32, 444), radius=18)
    draw.text((454, 214), "DESGLOSE DE FAMA DE CARRERA", font=font(11, True), fill=MUTED, anchor="lm")
    disciplines = [
        ("Kill Fame (PvP)", profile["kill_fame"], GREEN),
        ("Death Fame (Donado)", profile["death_fame"], RED),
        ("PvE Total", profile["pve_total"], CYAN),
        ("Crafting", profile["crafting_total"], GOLD),
        ("Gathering", profile["gathering_total"], VIOLET),
        ("Pesca + Granja", profile["fishing_fame"] + profile["farming_fame"], ORANGE),
    ]
    max_log = max(1.0, max(math.log10(max(10, val)) for _, val, _ in disciplines))
    by = 244
    for label, val, col in disciplines:
        draw.text((454, by + 10), label, font=font(13, True), fill=SUBTLE, anchor="lm")
        draw.text((w - 56, by + 10), fmt_int(val), font=font(13, True), fill=col, anchor="rm")
        bx0, bx1 = 626, w - 190
        draw.rounded_rectangle((bx0, by + 5, bx1, by + 15), radius=5, fill=TRACK_BG)
        if val > 0:
            frac = math.log10(max(10, val)) / max_log
            fw = max(8, int((bx1 - bx0) * frac))
            draw.rounded_rectangle((bx0, by + 5, bx0 + fw, by + 15), radius=5, fill=col)
        by += 32

    # Right Lower: PvE Zones + Signature Weapons (unframed clean icons!)
    _surface(canvas, (430, 460, w - 32, 658), radius=18)
    draw.text((454, 488), "ZONAS PvE Y ARSENAL RECIENTE", font=font(11, True), fill=MUTED, anchor="lm")

    pve_b = profile.get("pve_breakdown") or {}
    pve_sum = max(1, sum(pve_b.values()))
    zx0, zy0, zx1, zy1 = 454, 508, w - 56, 522
    zw = zx1 - zx0
    draw.rounded_rectangle((zx0, zy0, zx1, zy1), radius=6, fill=TRACK_BG)
    ordered_zones = sorted(((k, v) for k, v in pve_b.items() if v > 0), key=lambda kv: -kv[1])
    cur_x = zx0
    for idx, (zname, zval) in enumerate(ordered_zones):
        if cur_x >= zx1:
            break
        seg = max(6, int(zw * (zval / pve_sum)))
        end_x = min(zx1, cur_x + seg) if idx < len(ordered_zones) - 1 else zx1
        if end_x <= cur_x:
            break
        draw.rounded_rectangle((cur_x, zy0, end_x, zy1), radius=5, fill=PVE_ZONE_COLORS.get(zname, MUTED))
        cur_x = end_x + 2
    z_legend = " · ".join(f"{k} {round(v * 100 / pve_sum)}%" for k, v in ordered_zones[:5])
    draw.text((454, 540), fit(z_legend or "Sin PvE registrado", zw, font(11)), font=font(11), fill=MUTED, anchor="lm")

    weapons = list(dict.fromkeys(recent_weapons or []))[:6]
    if weapons:
        wx = 454
        for wtype in weapons:
            spec = parse_item_type(wtype)
            _draw_item_tile(canvas, wx, 556, 114, 92, {"Type": wtype, "Quality": 1}, spec.short_name, icons)
            wx += 120
    else:
        draw.text((454, 604), "Sin armas recientes registradas en Gameinfo.", font=font(13), fill=MUTED, anchor="lm")

    # Open editorial footer
    draw.rounded_rectangle((32, 686, 36, 714), radius=2, fill=diagnosis.accent_hex)
    draw.text((50, 700), fit(diagnosis.card_quote, w - 96, font(16, True)), font=font(16, True), fill=INK, anchor="lm")

    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_duel_card(
    left_profile: dict,
    right_profile: dict,
    diagnosis: DuelDiagnosis,
    background: Path,
    *,
    left_zvz: dict | None = None,
    right_zvz: dict | None = None,
) -> bytes:
    w, h = 1240, 668
    accent = CYAN if diagnosis.winner_name == left_profile["name"] else GOLD if diagnosis.winner_name == right_profile["name"] else VIOLET
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    draw.text((w // 2, 32), "TRIBUNAL DE COMPARACIÓN · CARA A CARA", font=font(11, True), fill=MUTED, anchor="mm")

    _surface(canvas, (32, 54, 520, 152), radius=18)
    draw.text((56, 88), fit(left_profile["name"], 350, font(30, True)), font=font(30, True), fill=INK, anchor="lm")
    draw.text((56, 122), fit(left_profile.get("guild") or "Sin gremio", 320, font(13)), font=font(13), fill=CYAN, anchor="lm")
    draw.text((494, 102), str(diagnosis.score_left), font=font(42, True), fill=CYAN, anchor="rm")

    _paste_cat_circle(canvas, background, w // 2, 102, 82)

    _surface(canvas, (w - 520, 54, w - 32, 152), radius=18)
    draw.text((w - 56, 88), fit(right_profile["name"], 350, font(30, True)), font=font(30, True), fill=INK, anchor="rm")
    draw.text((w - 56, 122), fit(right_profile.get("guild") or "Sin gremio", 320, font(13)), font=font(13), fill=GOLD, anchor="rm")
    draw.text((w - 494, 102), str(diagnosis.score_right), font=font(42, True), fill=GOLD, anchor="lm")

    _surface(canvas, (32, 170, w - 32, 586), radius=18)
    rows: list[tuple[str, float, float, str, str]] = [
        ("KILL FAME PvP", left_profile["kill_fame"], right_profile["kill_fame"], fmt_compact(left_profile["kill_fame"]), fmt_compact(right_profile["kill_fame"])),
        ("FAME RATIO (K/D)", left_profile["fame_ratio"], right_profile["fame_ratio"], f"{left_profile['fame_ratio']:.2f}", f"{right_profile['fame_ratio']:.2f}"),
        ("DEATH FAME (DONADO)", left_profile["death_fame"], right_profile["death_fame"], fmt_compact(left_profile["death_fame"]), fmt_compact(right_profile["death_fame"])),
        ("PvE TOTAL", left_profile["pve_total"], right_profile["pve_total"], fmt_compact(left_profile["pve_total"]), fmt_compact(right_profile["pve_total"])),
        (
            "ECONOMÍA (CRAFT + GATH)",
            left_profile["crafting_total"] + left_profile["gathering_total"],
            right_profile["crafting_total"] + right_profile["gathering_total"],
            fmt_compact(left_profile["crafting_total"] + left_profile["gathering_total"]),
            fmt_compact(right_profile["crafting_total"] + right_profile["gathering_total"]),
        ),
    ]
    if left_zvz or right_zvz:
        lz = left_zvz or {}
        rz = right_zvz or {}
        rows.append(
            (
                "BATALLAS ZvZ (30D)",
                lz.get("battles", 0),
                rz.get("battles", 0),
                f"{lz.get('battles', 0)} ({lz.get('kills', 0)}K/{lz.get('deaths', 0)}D)",
                f"{rz.get('battles', 0)} ({rz.get('kills', 0)}K/{rz.get('deaths', 0)}D)",
            )
        )

    ry = 200
    mid = w // 2
    half_bar = 350
    for label, lv, rv, ltxt, rtxt in rows:
        draw.text((mid, ry), label, font=font(11, True), fill=MUTED, anchor="mm")
        draw.text((mid - half_bar - 18, ry + 24), ltxt, font=font(16, True), fill=CYAN if lv >= rv else SUBTLE, anchor="rm")
        draw.text((mid + half_bar + 18, ry + 24), rtxt, font=font(16, True), fill=GOLD if rv >= lv else SUBTLE, anchor="lm")

        top_v = max(1e-6, lv, rv)
        draw.rounded_rectangle((mid - half_bar, ry + 18, mid - 8, ry + 30), radius=5, fill=TRACK_BG)
        lw = max(8, int((half_bar - 8) * (lv / top_v))) if lv > 0 else 0
        if lw:
            draw.rounded_rectangle((mid - 8 - lw, ry + 18, mid - 8, ry + 30), radius=5, fill=CYAN)

        draw.rounded_rectangle((mid + 8, ry + 18, mid + half_bar, ry + 30), radius=5, fill=TRACK_BG)
        rw = max(8, int((half_bar - 8) * (rv / top_v))) if rv > 0 else 0
        if rw:
            draw.rounded_rectangle((mid + 8, ry + 18, mid + 8 + rw, ry + 30), radius=5, fill=GOLD)
        ry += 64

    draw.rounded_rectangle((32, 612, 36, 640), radius=2, fill=accent)
    draw.text((50, 626), fit(diagnosis.card_quote, w - 96, font(16, True)), font=font(16, True), fill=INK, anchor="lm")

    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_squad_board(
    title: str,
    subtitle: str,
    rows: list[dict],
    awards: list[tuple[str, str, str]],
    background: Path,
    icons: dict[tuple[str, int], bytes | None],
    *,
    accent: str = GOLD,
) -> bytes:
    w = 1280
    shown_awards = awards[:4]
    awards_h = 104 if shown_awards else 0
    row_h = 64
    h = 142 + awards_h + max(1, len(rows)) * (row_h + 8) + 52
    canvas = _create_backdrop(background, (w, h))
    draw = ImageDraw.Draw(canvas)

    draw.text((32, 36), "OBSERVATORIO SATÍRICO · ALBION AMÉRICAS", font=font(11, True), fill=accent, anchor="lm")
    draw.text((32, 68), fit(title, 960, font(30, True)), font=font(30, True), fill=INK, anchor="lm")
    draw.text((32, 100), fit(subtitle, 960, font(13)), font=font(13), fill=MUTED, anchor="lm")
    _paste_cat_circle(canvas, background, w - 66, 68, 68)

    cur_y = 128
    if shown_awards:
        aw = (w - 64 - 12 * (len(shown_awards) - 1)) // len(shown_awards)
        ax = 32
        for idx, (award_title, winner, metric) in enumerate(shown_awards):
            acol = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            clean_title = award_title.encode("latin-1", "ignore").decode("latin-1").strip() or award_title
            _surface(canvas, (ax, cur_y, ax + aw, cur_y + 90), radius=14)
            draw.text((ax + 18, cur_y + 22), fit(clean_title.upper(), aw - 36, font(10, True)), font=font(10, True), fill=acol, anchor="lm")
            draw.text((ax + 18, cur_y + 48), fit(winner, aw - 36, font(20, True)), font=font(20, True), fill=INK, anchor="lm")
            draw.text((ax + 18, cur_y + 72), fit(metric, aw - 36, font(12)), font=font(12), fill=MUTED, anchor="lm")
            ax += aw + 12
        cur_y += awards_h

    max_primary = max(1, max((float(r.get("score") or 0) for r in rows), default=1))
    for idx, row in enumerate(rows):
        ry = cur_y + idx * (row_h + 8)
        rcol = GOLD if idx == 0 else CYAN if idx == 1 else GREEN if idx == 2 else MUTED
        _surface(canvas, (32, ry, w - 32, ry + row_h), radius=14)
        draw.text((58, ry + row_h // 2), f"#{idx + 1}", font=font(18, True), fill=rcol, anchor="mm")

        name_x = 92
        if row.get("weapon"):
            icon_bytes = icons.get((row["weapon"], 1))
            if icon_bytes:
                try:
                    with Image.open(BytesIO(icon_bytes)) as opened:
                        tile = opened.convert("RGBA").resize((46, 46), Image.Resampling.LANCZOS)
                    canvas.alpha_composite(tile, (86, ry + 9))
                    name_x = 142
                except OSError:
                    pass

        draw.text((name_x, ry + 22), fit(row["name"], 240, font(19, True)), font=font(19, True), fill=INK, anchor="lm")
        draw.text((name_x, ry + 45), fit(row.get("sub") or "", 290, font(12)), font=font(12), fill=MUTED, anchor="lm")

        bx0, bx1 = 420, 790
        draw.rounded_rectangle((bx0, ry + 27, bx1, ry + 37), radius=5, fill=TRACK_BG)
        score = float(row.get("score") or 0)
        if score > 0:
            fw = max(8, int((bx1 - bx0) * (score / max_primary)))
            draw.rounded_rectangle((bx0, ry + 27, bx0 + fw, ry + 37), radius=5, fill=row.get("bar_color") or rcol)

        draw.text((w - 52, ry + 22), fit(row.get("metric_top") or "", 420, font(15, True)), font=font(15, True), fill=INK, anchor="rm")
        draw.text((w - 52, ry + 45), fit(row.get("metric_bottom") or "", 420, font(12, True)), font=font(12, True), fill=row.get("badge_color") or SUBTLE, anchor="rm")

    draw.text((32, h - 22), f"Botmeh · Auditoría de los {len(rows)} jugadores seguidos en Albion Américas", font=font(11), fill=MUTED, anchor="lm")
    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_application_emoji_assets(background: Path) -> dict[str, bytes]:
    """Synthesizes clean 128x128 transparent PNG emojis without heavy borders."""
    assets: dict[str, bytes] = {}
    size = 128

    try:
        hi = size * 2
        with Image.open(background) as opened:
            photo = opened.convert("RGBA")
        w, h = photo.size
        crop = photo.crop((0, int(h * 0.03), w, min(h, int(h * 0.03) + w)))
        cat = ImageOps.fit(crop, (hi - 8, hi - 8), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (hi - 8, hi - 8), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, hi - 9, hi - 9), fill=255)
        img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        img.paste(cat, (4, 4), mask)
        smooth = img.resize((size, size), Image.Resampling.LANCZOS)
        buf = BytesIO()
        smooth.save(buf, format="PNG")
        assets["botmeh_gato"] = buf.getvalue()
    except OSError:
        pass

    specs = (
        ("botmeh_fame", "#f5b841", "F"),
        ("botmeh_silver", "#38bdf8", "S"),
        ("botmeh_kill", "#34d399", "K"),
        ("botmeh_death", "#fb7185", "X"),
        ("botmeh_tourist", "#a78bfa", "0"),
    )
    for name, color, glyph in specs:
        s = size * 2
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((16, 16, s - 16, s - 16), radius=56, fill=(17, 23, 34, 245))
        d.text((s // 2, s // 2 + 4), glyph, font=font(120, True), fill=color, anchor="mm")
        out = img.resize((size, size), Image.Resampling.LANCZOS)
        buf = BytesIO()
        out.save(buf, format="PNG")
        assets[name] = buf.getvalue()
    return assets


class VisualStudio:
    def __init__(self, client: AlbionClient, background: Path, players: dict[str, str]):
        self.client = client
        self.background = background
        self.players = players

    async def _fetch_icons(self, keys: set[tuple[str, int]]) -> dict[tuple[str, int], bytes | None]:
        ordered = sorted(keys)
        if not ordered:
            return {}
        results = await asyncio.gather(*(self.client.item_icon(*key) for key in ordered))
        return dict(zip(ordered, results, strict=True))

    async def build_combat(self, event: dict, diagnosis: CombatDiagnosis | None = None) -> bytes:
        keys = {
            equipment_key(fighter["Equipment"][slot])
            for fighter in (event.get("Killer") or {}, event.get("Victim") or {})
            for slot, _, _, _ in SLOTS
            if slot in (fighter.get("Equipment") or {})
        }
        icons = await self._fetch_icons(keys)
        return await asyncio.to_thread(render_combat_card, event, self.players, self.background, icons, diagnosis)

    async def build_loot(self, event: dict, valuation: dict) -> bytes:
        loot = valuation.get("top_loot") or (event.get("Victim") or {}).get("Inventory") or []
        keys = {equipment_key(item) for item in loot[:24] if item.get("Type")}
        icons = await self._fetch_icons(keys)
        return await asyncio.to_thread(render_loot_board, event, valuation, self.background, icons)

    async def build_battle(self, report: dict, diagnosis: BattleDiagnosis | None = None) -> bytes:
        keys = {
            (stats["weapon"], 1)
            for pid, stats in (report.get("participants") or {}).items()
            if pid in self.players and stats.get("weapon")
        }
        icons = await self._fetch_icons(keys)
        return await asyncio.to_thread(render_battle_infographic, report, self.players, self.background, icons, diagnosis)

    async def build_dossier(
        self,
        profile: dict,
        diagnosis: ProfileDiagnosis,
        *,
        battle_summary: dict | None = None,
        recent_weapons: list[str] | None = None,
    ) -> bytes:
        keys = {(w, 1) for w in (recent_weapons or [])[:6] if w}
        icons = await self._fetch_icons(keys)
        return await asyncio.to_thread(
            render_dossier_card,
            profile,
            diagnosis,
            self.background,
            icons,
            battle_summary=battle_summary,
            recent_weapons=recent_weapons,
        )

    async def build_duel(
        self,
        left_profile: dict,
        right_profile: dict,
        diagnosis: DuelDiagnosis,
        *,
        left_zvz: dict | None = None,
        right_zvz: dict | None = None,
    ) -> bytes:
        return await asyncio.to_thread(
            render_duel_card,
            left_profile,
            right_profile,
            diagnosis,
            self.background,
            left_zvz=left_zvz,
            right_zvz=right_zvz,
        )

    async def build_squad_board(
        self,
        title: str,
        subtitle: str,
        rows: list[dict],
        awards: list[tuple[str, str, str]],
        *,
        accent: str = GOLD,
    ) -> bytes:
        keys = {(r["weapon"], 1) for r in rows if r.get("weapon")}
        icons = await self._fetch_icons(keys)
        return await asyncio.to_thread(render_squad_board, title, subtitle, rows, awards, self.background, icons, accent=accent)

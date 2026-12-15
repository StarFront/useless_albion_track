from __future__ import annotations

import asyncio
import math
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from albion import AlbionClient, combat_time, parse_time
from items_catalog import (
    SLOT_LABELS_ES,
    enchant_color,
    kill_area_label,
    parse_item_type,
    quality_color,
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

INK = "#f8fafc"
MUTED = "#94a3b8"
SUBTLE = "#cbd5e1"
BG_DARK = "#080d18"
PANEL_FILL = (15, 23, 42, 224)
PANEL_ALT = (21, 32, 54, 234)
SLOT_FILL = (24, 35, 58, 240)
BORDER = (56, 74, 106, 210)
BORDER_SOFT = (44, 60, 88, 180)
GREEN = "#34d399"
RED = "#fb7185"
GOLD = "#fbbf24"
CYAN = "#38bdf8"
VIOLET = "#c084fc"
ORANGE = "#fb923c"

ROLE_COLORS: dict[str, str] = {
    "tank": "#60a5fa",
    "healer": "#34d399",
    "melee": "#fb7185",
    "ranged": "#fbbf24",
    "support": "#c084fc",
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
SERIES_PALETTE = ("#38bdf8", "#34d399", "#fb7185", "#fbbf24", "#c084fc", "#fb923c")
PVE_ZONE_COLORS: dict[str, str] = {
    "Avalon": "#fbbf24",
    "Outlands": "#fb7185",
    "Mists": "#38bdf8",
    "Hellgate": "#f97316",
    "Corrupted": "#c084fc",
    "Royal": "#34d399",
}


def hex_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha


@lru_cache(maxsize=48)
def font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.FreeTypeFont:
    if mono:
        files = (
            ("DejaVuSansMono-Bold.ttf", "consolab.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf")
            if bold
            else ("DejaVuSansMono.ttf", "consola.ttf", "DejaVuSans.ttf", "arial.ttf")
        )
    elif bold:
        files = ("DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf")
    else:
        files = ("DejaVuSans.ttf", "segoeui.ttf", "arial.ttf")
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


def _create_backdrop(background: Path, size: tuple[int, int], accent: str) -> Image.Image:
    w, h = size
    with Image.open(background) as opened:
        photo = opened.convert("RGB")
    fitted = ImageOps.fit(photo, (w, h), method=Image.Resampling.LANCZOS)
    blurred = fitted.filter(ImageFilter.GaussianBlur(radius=14))
    base = Image.blend(blurred, Image.new("RGB", (w, h), BG_DARK), 0.86).convert("RGBA")

    # Atmospheric radial accent glow at top center
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    r, g, b, _ = hex_rgba(accent)
    for step in range(18, 0, -1):
        rad_x = int(w * 0.45 * (step / 18))
        rad_y = int(h * 0.38 * (step / 18))
        alpha = int(3 + (18 - step) * 2.2)
        gdraw.ellipse((w // 2 - rad_x, -rad_y // 2, w // 2 + rad_x, rad_y), fill=(r, g, b, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=38))
    base = Image.alpha_composite(base, glow)

    # Subtle tactical dot-grid
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gr = ImageDraw.Draw(grid)
    for gx in range(20, w, 32):
        for gy in range(20, h, 32):
            gr.point((gx, gy), fill=(148, 163, 184, 24))
    base = Image.alpha_composite(base, grid)

    # Top glowing hairline accent
    top_draw = ImageDraw.Draw(base)
    top_draw.rectangle((0, 0, w, 5), fill=hex_rgba(accent, 235))
    return base


def _glass_panel(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = 18,
    fill: tuple[int, int, int, int] = PANEL_FILL,
    outline: tuple[int, int, int, int] = BORDER,
    accent_top: str | None = None,
) -> None:
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=2)
    x0, y0, x1, _ = box
    d.line((x0 + radius, y0 + 2, x1 - radius, y0 + 2), fill=(255, 255, 255, 26), width=1)
    if accent_top:
        d.rounded_rectangle(
            (x0 + 18, y0, x1 - 18, y0 + 4),
            radius=2,
            fill=hex_rgba(accent_top, 230),
        )
    canvas.alpha_composite(overlay)


def _draw_pill(
    canvas: Image.Image,
    x: int,
    y: int,
    text: str,
    *,
    bg: tuple[int, int, int, int],
    fg: str = INK,
    border: tuple[int, int, int, int] | None = None,
    size: int = 13,
    bold: bool = True,
    pad_x: int = 12,
    height: int = 26,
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
    d.rounded_rectangle((x0, y0, x1, y1), radius=height // 2, fill=bg, outline=border, width=1 if border else 0)
    d.text(((x0 + x1) // 2, (y0 + y1) // 2), text, font=tf, fill=fg, anchor="mm")
    canvas.alpha_composite(overlay)
    return pw


def _paste_cat_portrait(
    canvas: Image.Image,
    background: Path,
    box: tuple[int, int, int, int],
    *,
    radius: int = 18,
    accent: str = GOLD,
    stamp: str | None = None,
) -> None:
    x0, y0, x1, y1 = box
    pw, ph = x1 - x0, y1 - y0
    with Image.open(background) as opened:
        photo = opened.convert("RGBA")
    portrait = ImageOps.fit(photo, (pw, ph), method=Image.Resampling.LANCZOS)

    # Bottom vignette so stamp text pops cleanly
    if stamp:
        vig = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        vd = ImageDraw.Draw(vig)
        fade_h = min(105, ph // 2)
        for row in range(fade_h):
            alpha = int((row / fade_h) ** 1.6 * 220)
            vd.line((0, ph - fade_h + row, pw, ph - fade_h + row), fill=(8, 13, 24, alpha))
        portrait = Image.alpha_composite(portrait, vig)

    mask = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=radius, fill=255)
    canvas.paste(portrait, (x0, y0), mask)

    frame = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    fd = ImageDraw.Draw(frame)
    fd.rounded_rectangle(box, radius=radius, outline=hex_rgba(accent, 215), width=3)
    canvas.alpha_composite(frame)

    if stamp:
        _draw_pill(
            canvas,
            (x0 + x1) // 2,
            y1 - 24,
            stamp.upper(),
            bg=hex_rgba(accent, 235),
            fg="#090e1a",
            size=14,
            bold=True,
            pad_x=16,
            height=30,
            anchor="mm",
        )


def _paste_cat_circle(canvas: Image.Image, background: Path, cx: int, cy: int, diameter: int, accent: str) -> None:
    scale = 2
    hi = diameter * scale
    with Image.open(background) as opened:
        photo = opened.convert("RGBA")
    w, h = photo.size
    crop_h = min(h, int(w * 1.1))
    cropped = photo.crop((0, int(h * 0.03), w, min(h, int(h * 0.03) + crop_h)))
    face = ImageOps.fit(cropped, (hi, hi), method=Image.Resampling.LANCZOS)
    mask = Image.new("L", (hi, hi), 0)
    ImageDraw.Draw(mask).ellipse((4, 4, hi - 5, hi - 5), fill=255)
    badge = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    badge.paste(face, (0, 0), mask)
    ImageDraw.Draw(badge).ellipse((3, 3, hi - 4, hi - 4), outline=hex_rgba(accent, 240), width=6)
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
) -> None:
    spec = parse_item_type(item.get("Type") if item else None)
    q = max(1, min(5, int((item or {}).get("Quality") or 1)))
    enc_hex = enchant_color(spec.enchant) if item else "#334155"
    outline_rgba = hex_rgba(enc_hex, 230 if item and spec.enchant > 0 else 155)

    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    d.rounded_rectangle((x, y, x + w, y + h), radius=12, fill=SLOT_FILL, outline=outline_rgba, width=2 if spec.enchant else 1)
    if item and spec.enchant > 0:
        # Inner enchantment corner sheen
        d.rounded_rectangle((x + 2, y + 2, x + w - 2, y + 7), radius=3, fill=hex_rgba(enc_hex, 85))
    canvas.alpha_composite(overlay)

    icon_bytes = icons.get(equipment_key(item)) if item else None
    icon_size = min(w - 18, h - 22, 62)
    drawn_icon = False
    if icon_bytes:
        try:
            with Image.open(BytesIO(icon_bytes)) as opened:
                tile = opened.convert("RGBA").resize((icon_size, icon_size), Image.Resampling.LANCZOS)
            ix = x + (w - icon_size) // 2
            iy = y + max(4, (h - 18 - icon_size) // 2)
            canvas.alpha_composite(tile, (ix, iy))
            drawn_icon = True
        except OSError:
            drawn_icon = False

    draw = ImageDraw.Draw(canvas)
    if not drawn_icon:
        fallback = spec.tier_code if item else "—"
        draw.text((x + w // 2, y + (h - 16) // 2), fallback, font=font(17, True), fill=MUTED, anchor="mm")

    if item:
        # Tier.enchant pill (top-left)
        tier_text = spec.tier_code.lstrip("T")
        if tier_text and tier_text != "—":
            pill = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill)
            pd.rounded_rectangle((x + 5, y + 5, x + 36, y + 21), radius=5, fill=(9, 14, 24, 210))
            pd.text((x + 20, y + 13), tier_text, font=font(10, True), fill=enc_hex if spec.enchant else SUBTLE, anchor="mm")
            canvas.alpha_composite(pill)

        # Quality gem dot (top-right)
        if q >= 2:
            q_col = hex_rgba(quality_color(q), 240)
            dot = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            dd = ImageDraw.Draw(dot)
            dd.ellipse((x + w - 15, y + 7, x + w - 7, y + 15), fill=q_col, outline=(9, 14, 24, 230), width=1)
            canvas.alpha_composite(dot)

        # Optional count / silver sub_right tag
        if sub_right:
            pill2 = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            p2d = ImageDraw.Draw(pill2)
            tw = int(font(10, True).getlength(sub_right)) + 10
            p2d.rounded_rectangle((x + w - tw - 4, y + h - 34, x + w - 4, y + h - 19), radius=5, fill=(9, 14, 24, 215))
            p2d.text((x + w - tw // 2 - 4, y + h - 27), sub_right, font=font(10, True), fill=GOLD, anchor="mm")
            canvas.alpha_composite(pill2)

    draw.text((x + w // 2, y + h - 10), fit(label, w - 10, font(11)), font=font(11), fill=SUBTLE, anchor="mm")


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
    pw, ph = 390, 566
    _glass_panel(canvas, (x, y, x + pw, y + ph), radius=20, accent_top=accent)
    draw = ImageDraw.Draw(canvas)

    # Role caption + silver value pill
    draw.text((x + 22, y + 28), caption, font=font(14, True), fill=accent, anchor="lm")
    if silver_value > 0:
        _draw_pill(
            canvas,
            x + pw - 20,
            y + 28,
            f"~{fmt_compact(silver_value)} silver",
            bg=(251, 191, 36, 36),
            fg=GOLD,
            border=(251, 191, 36, 130),
            size=12,
            height=24,
            pad_x=10,
            anchor="rm",
        )

    # Player name
    draw.text((x + 22, y + 62), fit(fighter.get("Name") or "Desconocido", 346, font(30, True)), font=font(30, True), fill=INK, anchor="lm")

    # Guild [Alliance] + IP pill
    guild = fighter.get("GuildName") or "Sin gremio"
    ally = fighter.get("AllianceName")
    guild_line = f"[{ally}] {guild}" if ally else guild
    draw.text((x + 22, y + 96), fit(guild_line, 210, font(14)), font=font(14), fill=MUTED, anchor="lm")

    ip = int(fighter.get("AverageItemPower") or 0)
    if ip:
        diff_txt = f" ({ip_diff:+d})" if ip_diff and abs(ip_diff) >= 15 else ""
        ip_fg = GREEN if ip_diff >= 40 else RED if ip_diff <= -40 else INK
        _draw_pill(
            canvas,
            x + pw - 20,
            y + 96,
            f"IP {ip}{diff_txt}",
            bg=(30, 41, 59, 235),
            fg=ip_fg,
            border=BORDER,
            size=13,
            height=26,
            pad_x=10,
            anchor="rm",
        )

    # Weapon subtitle
    mh = ((fighter.get("Equipment") or {}).get("MainHand") or {}).get("Type")
    if mh:
        spec = parse_item_type(mh)
        draw.text((x + 22, y + 122), fit(f"{spec.tier_code} {spec.short_name}", 346, font(13, True)), font=font(13, True), fill=SUBTLE, anchor="lm")

    draw.line((x + 22, y + 140, x + pw - 22, y + 140), fill=(51, 65, 85, 190), width=1)

    # Equipment grid (3x3 + mount centered)
    tile_w, tile_h = 108, 92
    gap_x, gap_y = 11, 10
    start_x = x + 22
    start_y = y + 154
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
    w, h = 1280, 760
    canvas = _create_backdrop(background, (w, h), diag.accent_hex)
    draw = ImageDraw.Draw(canvas)

    # Header bar
    _draw_pill(
        canvas,
        28,
        42,
        f"ALBION AMÉRICAS · {kill_area_label(event.get('KillArea')).upper()}",
        bg=(30, 41, 59, 225),
        fg=SUBTLE,
        border=BORDER,
        size=12,
        height=28,
        pad_x=14,
        anchor="lm",
    )
    draw.text((w // 2, 42), fit(diag.title, 480, font(38, True)), font=font(38, True), fill=diag.accent_hex, anchor="mm")
    ts = combat_time(event).strftime("%d/%m %H:%M UTC")
    _draw_pill(
        canvas,
        w - 28,
        42,
        f"#{event['EventId']} · {ts}",
        bg=(30, 41, 59, 210),
        fg=MUTED,
        border=BORDER_SOFT,
        size=12,
        bold=False,
        height=28,
        pad_x=12,
        anchor="rm",
    )

    killer = event.get("Killer") or {}
    victim = event.get("Victim") or {}
    k_ip = int(killer.get("AverageItemPower") or 0)
    v_ip = int(victim.get("AverageItemPower") or 0)
    ip_diff = (k_ip - v_ip) if (k_ip and v_ip) else 0
    valuation = event.get("Valuation") or {}

    # Left & Right Fighter Panels
    _draw_fighter_panel(
        canvas,
        28,
        84,
        "ASESINO",
        GREEN,
        killer,
        icons,
        ip_diff=ip_diff,
        silver_value=int(valuation.get("killer_gear") or 0),
    )
    _draw_fighter_panel(
        canvas,
        w - 28 - 390,
        84,
        "VÍCTIMA",
        RED,
        victim,
        icons,
        ip_diff=-ip_diff,
        silver_value=int(valuation.get("victim_gear") or 0),
    )

    # Center Column (x: 438..842 -> width 404)
    cx0, cx1 = 438, 842
    _paste_cat_portrait(canvas, background, (cx0 + 26, 84, cx1 - 26, 390), radius=20, accent=diag.accent_hex, stamp=diag.stamp)

    # Metrics Cards (2-column row: Fame PvP + Estimated Loss/Participants)
    mid_y = 406
    card_w = 196
    card_h = 84
    _glass_panel(canvas, (cx0, mid_y, cx0 + card_w, mid_y + card_h), radius=15, fill=PANEL_ALT)
    draw.text((cx0 + card_w // 2, mid_y + 24), "FAMA PvP", font=font(12, True), fill=MUTED, anchor="mm")
    draw.text((cx0 + card_w // 2, mid_y + 54), fmt_int(int(event.get("TotalVictimKillFame") or 0)), font=font(23, True), fill=INK, anchor="mm")

    rx0 = cx0 + card_w + 12
    _glass_panel(canvas, (rx0, mid_y, cx1, mid_y + card_h), radius=15, fill=PANEL_ALT)
    total_loss = int(valuation.get("total_victim_loss") or 0)
    gold_eq = valuation.get("gold_equiv")
    if total_loss > 0:
        draw.text(((rx0 + cx1) // 2, mid_y + 22), "BOTÍN + SET (SILVER)", font=font(11, True), fill=MUTED, anchor="mm")
        draw.text(((rx0 + cx1) // 2, mid_y + 48), f"~{fmt_compact(total_loss)}", font=font(23, True), fill=GOLD, anchor="mm")
        if gold_eq:
            draw.text(((rx0 + cx1) // 2, mid_y + 70), f"≈ {gold_eq} oro", font=font(11), fill=MUTED, anchor="mm")
    else:
        num_p = max(1, int(event.get("NumberOfParticipants") or len(event.get("Participants") or []) or 1))
        inv_n = len(victim.get("Inventory") or [])
        draw.text(((rx0 + cx1) // 2, mid_y + 24), "COMBATE", font=font(12, True), fill=MUTED, anchor="mm")
        draw.text(((rx0 + cx1) // 2, mid_y + 54), f"{num_p} vs 1", font=font(23, True), fill=diag.accent_hex, anchor="mm")
        if inv_n:
            draw.text(((rx0 + cx1) // 2, mid_y + 72), f"{inv_n} objetos en bolsa", font=font(10), fill=MUTED, anchor="mm")

    # Damage & Participation Split Panel
    bar_y = 502
    _glass_panel(canvas, (cx0, bar_y, cx1, bar_y + 74), radius=14, fill=PANEL_ALT)
    parts = event.get("Participants") or []
    num_p = max(1, int(event.get("NumberOfParticipants") or len(parts) or 1))
    draw.text((cx0 + 16, bar_y + 18), f"REPARTO DE DAÑO ({num_p} PARTICIPANTE{'S' if num_p != 1 else ''})", font=font(11, True), fill=MUTED, anchor="lm")

    bx0, by0, bx1, by1 = cx0 + 16, bar_y + 34, cx1 - 16, bar_y + 48
    bw = bx1 - bx0
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=7, fill="#1e293b")
    total_dmg = sum(int(p.get("DamageDone") or 0) for p in parts)
    if parts and total_dmg > 0:
        cur_x = bx0
        legend_bits = []
        for idx, actor in enumerate(parts[:4]):
            dmg = int(actor.get("DamageDone") or 0)
            if dmg <= 0:
                continue
            share = dmg / total_dmg
            if cur_x >= bx1:
                break
            seg_w = max(6, int(bw * share))
            end_x = min(bx1, cur_x + seg_w) if idx < len(parts[:4]) - 1 else bx1
            if end_x <= cur_x:
                break
            col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            draw.rounded_rectangle((cur_x, by0, end_x, by1), radius=5, fill=col)
            legend_bits.append(f"{actor.get('Name', '?')[:10]} {round(share * 100)}%")
            cur_x = end_x + 2
        draw.text((cx0 + 16, bar_y + 60), fit(" · ".join(legend_bits), bw, font(11)), font=font(11), fill=SUBTLE, anchor="lm")
    else:
        draw.rounded_rectangle((bx0, by0, bx1, by1), radius=7, fill=GREEN if num_p == 1 else CYAN)
        fallback_lbl = (
            f"{killer.get('Name', 'Asesino')} 100% · Duelo 1v1"
            if num_p == 1
            else f"{killer.get('Name', 'Asesino')} + {num_p - 1} más · {num_p}v1"
        )
        draw.text((cx0 + 16, bar_y + 60), fit(fallback_lbl, bw, font(11)), font=font(11), fill=SUBTLE, anchor="lm")

    # Meh-ómetro / Humiliation Score Gauge
    meh_y = 588
    _glass_panel(canvas, (cx0, meh_y, cx1, meh_y + 62), radius=14, fill=PANEL_ALT)
    draw.text((cx0 + 16, meh_y + 20), diag.meh_label, font=font(11, True), fill=MUTED, anchor="lm")
    draw.text((cx1 - 16, meh_y + 20), f"{diag.meh_score}/100", font=font(14, True), fill=diag.accent_hex, anchor="rm")
    gx0, gy0, gx1, gy1 = cx0 + 16, meh_y + 38, cx1 - 16, meh_y + 50
    draw.rounded_rectangle((gx0, gy0, gx1, gy1), radius=6, fill="#1e293b")
    fill_w = max(12, int((gx1 - gx0) * (diag.meh_score / 100)))
    draw.rounded_rectangle((gx0, gy0, gx0 + fill_w, gy1), radius=6, fill=diag.accent_hex)

    # Bottom Satirical Verdict Bar
    foot_y0, foot_y1 = 668, 734
    _glass_panel(canvas, (28, foot_y0, w - 28, foot_y1), radius=16, fill=PANEL_ALT)
    draw.rounded_rectangle((28, foot_y0 + 10, 35, foot_y1 - 10), radius=3, fill=diag.accent_hex)
    draw.text((52, (foot_y0 + foot_y1) // 2 - 11), "VEREDICTO DEL GATO", font=font(11, True), fill=diag.accent_hex, anchor="lm")
    draw.text(
        (52, (foot_y0 + foot_y1) // 2 + 10),
        fit(diag.card_quote, w - 110, font(17, True)),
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
    h = 285 + rows * 124
    canvas = _create_backdrop(background, (w, h), GOLD)
    draw = ImageDraw.Draw(canvas)

    draw.text((34, 42), "AUTOPSIA DE MOCHILA", font=font(14, True), fill=GOLD, anchor="lm")
    draw.text((34, 72), fit(f"Botín perdido por {victim.get('Name', 'Víctima')}", 720, font(30, True)), font=font(30, True), fill=INK, anchor="lm")
    _paste_cat_circle(canvas, background, w - 58, 56, 62, GOLD)

    # KPI Row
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
    kx = 34
    kw = (w - 68 - 36) // 4
    for label, val, col in kpis:
        _glass_panel(canvas, (kx, 108, kx + kw, 174), radius=14, fill=PANEL_ALT)
        draw.text((kx + 16, 128), label, font=font(11, True), fill=MUTED, anchor="lm")
        draw.text((kx + 16, 154), fit(val, kw - 30, font(20, True)), font=font(20, True), fill=col, anchor="lm")
        kx += kw + 12

    if not loot:
        _glass_panel(canvas, (34, 194, w - 34, h - 28), radius=16)
        draw.text((w // 2, (194 + h - 28) // 2), "Mochila completamente vacía · Roaming nivel presupuesto cero.", font=font(22, True), fill=MUTED, anchor="mm")
    else:
        tw, th = 176, 112
        gx, gy = 11, 12
        sx0, sy0 = 34, 194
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
            _draw_item_tile(canvas, tx, ty, tw, th, item, lbl, icons, sub_right=badge)

    draw.text((34, h - 26), f"Evento #{event.get('EventId')} · Precios estimados vía Albion Online Data Project (Américas)", font=font(12), fill=MUTED, anchor="lm")
    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_timeline_chart(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    report: dict,
) -> None:
    x0, y0, x1, y1 = box
    _glass_panel(canvas, box, radius=18)
    draw = ImageDraw.Draw(canvas)
    draw.text((x0 + 20, y0 + 24), "RITMO DE BAJAS EN LA BATALLA", font=font(13, True), fill=CYAN, anchor="lm")

    series = report.get("timeline") or []
    start_dt = parse_time(report["start"])
    end_dt = parse_time(report["end"])
    total_sec = max(1.0, (end_dt - start_dt).total_seconds())

    # Chart inner plot box
    px0, py0, px1, py1 = x0 + 48, y0 + 52, x1 - 22, y1 - 74
    pw, ph = px1 - px0, py1 - py0

    # Grid lines
    for step in range(5):
        gy = py0 + int(ph * step / 4)
        draw.line((px0, gy, px1, gy), fill=(51, 65, 85, 130), width=1)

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
        # Y-axis labels
        draw.text((px0 - 8, py0), str(max_y), font=font(11), fill=MUTED, anchor="rm")
        draw.text((px0 - 8, (py0 + py1) // 2), str(max_y // 2), font=font(11), fill=MUTED, anchor="rm")
        draw.text((px0 - 8, py1), "0", font=font(11), fill=MUTED, anchor="rm")

        # Draw each series curve + translucent area
        for idx, (sname, pts) in enumerate(parsed_series):
            col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            coords = [(px0, py1)]
            for t, val in pts:
                cx = px0 + int((min(t, total_sec) / total_sec) * pw)
                cy = py1 - int((val / max_y) * (ph - 6))
                coords.append((cx, cy))
            if coords[-1][0] < px1:
                coords.append((px1, coords[-1][1]))
            # Area fill
            area = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ad = ImageDraw.Draw(area)
            poly = coords + [(px1, py1), (px0, py1)]
            ad.polygon(poly, fill=hex_rgba(col, 42))
            canvas.alpha_composite(area)
            draw.line(coords, fill=col, width=3, joint="curve")
            for cx, cy in coords[1:]:
                draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=col)

        # Legend
        lx = x0 + 20
        for idx, (sname, pts) in enumerate(parsed_series[:4]):
            col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            lbl = f"{fit(sname, 110, font(11, True))} ({pts[-1][1]})"
            draw.rounded_rectangle((lx, y1 - 54, lx + 10, y1 - 44), radius=3, fill=col)
            draw.text((lx + 15, y1 - 49), lbl, font=font(11, True), fill=SUBTLE, anchor="lm")
            lx += int(font(11, True).getlength(lbl)) + 28
            if lx > x1 - 90:
                break
    else:
        # Fallback: clean alliance/guild kills bar chart when timeline has few points
        guilds = (report.get("guilds") or [])[:4]
        if guilds:
            max_k = max(1, max(g["kills"] for g in guilds))
            by = py0 + 8
            for idx, g in enumerate(guilds):
                col = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
                draw.text((x0 + 20, by + 10), fit(g["name"], 180, font(12, True)), font=font(12, True), fill=INK, anchor="lm")
                bar_x0 = x0 + 210
                bar_w = max(10, int((x1 - 95 - bar_x0) * (g["kills"] / max_k)))
                draw.rounded_rectangle((bar_x0, by + 3, x1 - 95, by + 17), radius=6, fill="#1e293b")
                if g["kills"] > 0:
                    draw.rounded_rectangle((bar_x0, by + 3, bar_x0 + bar_w, by + 17), radius=6, fill=col)
                draw.text((x1 - 22, by + 10), f"{g['kills']}K/{g['deaths']}D", font=font(12, True), fill=col, anchor="rm")
                by += 32
        else:
            draw.text(((px0 + px1) // 2, (py0 + py1) // 2), "Sin serie cronológica indexada", font=font(14), fill=MUTED, anchor="mm")

    # Role composition bar along bottom of left card
    roles = report.get("roles") or {}
    total_r = sum(roles.values())
    if total_r > 0:
        ry0, ry1 = y1 - 28, y1 - 14
        rx0, rx1 = x0 + 20, x1 - 20
        rw = rx1 - rx0
        draw.rounded_rectangle((rx0, ry0, rx1, ry1), radius=6, fill="#1e293b")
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
        draw.text((x0 + 20, y1 - 36), fit(role_summary, rw, font(10, True)), font=font(10, True), fill=MUTED, anchor="lm")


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
    h = 560 + squad_rows * 116 + 78
    canvas = _create_backdrop(background, (w, h), diag.accent_hex)
    draw = ImageDraw.Draw(canvas)

    # Header
    started = parse_time(report["start"])
    ended = parse_time(report["end"])
    dur_s = max(0, int((ended - started).total_seconds()))
    mins, secs = divmod(dur_s, 60)

    _draw_pill(
        canvas,
        28,
        36,
        f"SALA DE GUERRA · ALBION AMÉRICAS",
        bg=(30, 41, 59, 225),
        fg=CYAN,
        border=BORDER,
        size=12,
        height=26,
        anchor="lm",
    )
    _draw_pill(
        canvas,
        w - 28,
        36,
        diag.stamp,
        bg=hex_rgba(diag.accent_hex, 235),
        fg="#080d18",
        size=13,
        height=28,
        pad_x=14,
        anchor="rm",
    )
    draw.text((28, 76), fit(f"BATALLA #{report['id']}" + (f" · {report['location']}" if report.get("location") else ""), 880, font(32, True)), font=font(32, True), fill=INK, anchor="lm")
    draw.text((w - 28, 76), started.strftime("%d/%m/%Y · %H:%M UTC"), font=font(14), fill=MUTED, anchor="rm")

    # KPI strip
    kpis = [
        ("COMBATIENTES", fmt_int(report["total_players"]), INK),
        ("BAJAS TOTALES", fmt_int(report["total_kills"]), RED),
        ("FAMA PvP TOTAL", fmt_compact(report["total_fame"]), GOLD),
        ("DURACIÓN", f"{mins}m {secs:02d}s", CYAN),
        ("ESCUADRÓN EN ACTA", f"{len(tracked_items)}/{len(players)}", GREEN),
    ]
    kx = 28
    kw = (w - 56 - 48) // 5
    for label, val, col in kpis:
        _glass_panel(canvas, (kx, 106, kx + kw, 170), radius=14, fill=PANEL_ALT)
        draw.text((kx + 16, 125), label, font=font(11, True), fill=MUTED, anchor="lm")
        draw.text((kx + 16, 151), val, font=font(22, True), fill=col, anchor="lm")
        kx += kw + 12

    # Middle 2 columns: Timeline + Roles (left) & Top Guilds + Leaders (right)
    _draw_timeline_chart(canvas, (28, 186, 628, 466), report)

    # Right panel: Top Guilds & Battle Leaders
    rx0, ry0, rx1, ry1 = 644, 186, w - 28, 466
    _glass_panel(canvas, (rx0, ry0, rx1, ry1), radius=18)
    draw.text((rx0 + 20, ry0 + 24), "CHOQUE DE GREMIOS Y LÍDERES", font=font(13, True), fill=GOLD, anchor="lm")

    guilds = (report.get("guilds") or [])[:5]
    if guilds:
        max_p = max(1, max(g["players"] for g in guilds))
        gy = ry0 + 50
        for idx, g in enumerate(guilds):
            glabel = f"[{g['alliance']}] {g['name']}" if g.get("alliance") else g["name"]
            draw.text((rx0 + 20, gy + 10), fit(glabel, 235, font(13, True)), font=font(13, True), fill=INK, anchor="lm")
            draw.text((rx0 + 270, gy + 10), f"{g['players']}p", font=font(12, True), fill=SUBTLE, anchor="lm")
            if g.get("avg_ip"):
                draw.text((rx0 + 318, gy + 10), f"IP {g['avg_ip']}", font=font(11), fill=MUTED, anchor="lm")
            draw.text((rx1 - 20, gy + 10), f"{g['kills']}K / {g['deaths']}D · {fmt_compact(g['fame'])}", font=font(12, True), fill=SERIES_PALETTE[idx % len(SERIES_PALETTE)], anchor="rm")
            bar_w = max(8, int((rx1 - rx0 - 40) * (g["players"] / max_p)))
            draw.rounded_rectangle((rx0 + 20, gy + 24, rx1 - 20, gy + 30), radius=3, fill="#1e293b")
            draw.rounded_rectangle((rx0 + 20, gy + 24, rx0 + 20 + bar_w, gy + 30), radius=3, fill=SERIES_PALETTE[idx % len(SERIES_PALETTE)])
            gy += 36
    else:
        draw.text(((rx0 + rx1) // 2, ry0 + 110), "Sin desglose de gremios en esta fuente", font=font(14), fill=MUTED, anchor="mm")

    # Battle MVPs mini strip
    leaders = report.get("leaders") or {}
    lead_bits = []
    if leaders.get("damage"):
        lead_bits.append(f"Daño: {leaders['damage']['name']} ({fmt_compact(leaders['damage']['value'])})")
    if leaders.get("healing"):
        lead_bits.append(f"Cura: {leaders['healing']['name']} ({fmt_compact(leaders['healing']['value'])})")
    if leaders.get("most_expensive_death"):
        lead_bits.append(f"Piñata: {leaders['most_expensive_death']['name']} ({fmt_compact(leaders['most_expensive_death']['value'])})")
    if lead_bits:
        draw.line((rx0 + 20, ry1 - 42, rx1 - 20, ry1 - 42), fill=BORDER_SOFT, width=1)
        draw.text((rx0 + 20, ry1 - 21), fit(" · ".join(lead_bits), rx1 - rx0 - 40, font(11, True)), font=font(11, True), fill=SUBTLE, anchor="lm")

    # Lower Section: Squad Audit Cards
    draw.text((28, 492), "AUDITORÍA INDIVIDUAL DEL ESCUADRÓN", font=font(14, True), fill=diag.accent_hex, anchor="lm")
    if not tracked_items:
        _glass_panel(canvas, (28, 514, w - 28, 610), radius=16)
        draw.text((w // 2, 562), "Ningún jugador seguido figura en este reporte.", font=font(18, True), fill=MUTED, anchor="mm")
    else:
        cw = (w - 56 - 16) // 2
        ch = 104
        max_dmg = max(1, max((st.get("damage") or 0) for _, st in tracked_items))
        max_heal = max(1, max((st.get("healing") or 0) for _, st in tracked_items))
        for idx, (pid, st) in enumerate(tracked_items):
            col_i = idx % 2
            row_i = idx // 2
            cx = 28 + col_i * (cw + 16)
            cy = 514 + row_i * (ch + 12)
            badge = diag.player_badges.get(pid, "EN FILAS")
            is_tourist = badge == "TURISTA 0/0/0"
            b_col = GOLD if is_tourist else GREEN if badge in ("MVP ESCUADRÓN", "SANTO HEALER") else RED if badge == "BOLSA DE FAMA" else CYAN
            _glass_panel(canvas, (cx, cy, cx + cw, cy + ch), radius=16, fill=PANEL_ALT, accent_top=b_col if is_tourist or badge == "MVP ESCUADRÓN" else None)

            # Weapon icon tile
            weapon_type = st.get("weapon")
            weapon_item = {"Type": weapon_type, "Quality": 1} if weapon_type else None
            _draw_item_tile(canvas, cx + 14, cy + 12, 74, 80, weapon_item, ROLE_LABELS_ES.get((st.get("role") or "").lower(), "Rol"), icons)

            # Name + Guild + Badge
            tx = cx + 102
            draw.text((tx, cy + 25), fit(st["name"], 240, font(20, True)), font=font(20, True), fill=INK, anchor="lm")
            _draw_pill(
                canvas,
                cx + cw - 16,
                cy + 25,
                badge,
                bg=hex_rgba(b_col, 42),
                fg=b_col,
                border=hex_rgba(b_col, 150),
                size=11,
                height=24,
                pad_x=10,
                anchor="rm",
            )
            sub_bits = []
            if st.get("guild"):
                sub_bits.append(st["guild"])
            if st.get("ip"):
                sub_bits.append(f"IP {st['ip']}")
            if weapon_type:
                sub_bits.append(parse_item_type(weapon_type).short_name)
            draw.text((tx, cy + 49), fit(" · ".join(sub_bits) or "Sin gremio", cw - 120, font(12)), font=font(12), fill=MUTED, anchor="lm")

            # K/D/A + Fame + Damage/Heal bars
            kda = f"{st['kills']}K · {st['deaths']}D · {st.get('assists', 0)}A · {fmt_compact(st['fame'])} fama"
            draw.text((tx, cy + 72), kda, font=font(13, True), fill=SUBTLE, anchor="lm")

            dmg = int(st.get("damage") or 0)
            heal = int(st.get("healing") or 0)
            dh_txt = f"Daño {fmt_compact(dmg)} · Cura {fmt_compact(heal)}"
            draw.text((cx + cw - 16, cy + 72), dh_txt, font=font(12, True), fill=ORANGE if dmg >= heal else GREEN, anchor="rm")

            # Micro impact bar
            bx0, bx1 = tx, cx + cw - 16
            draw.rounded_rectangle((bx0, cy + 87, bx1, cy + 94), radius=3, fill="#1e293b")
            if heal > dmg and heal > 0:
                fw = max(8, int((bx1 - bx0) * (heal / max_heal)))
                draw.rounded_rectangle((bx0, cy + 87, bx0 + fw, cy + 94), radius=3, fill=GREEN)
            elif dmg > 0:
                fw = max(8, int((bx1 - bx0) * (dmg / max_dmg)))
                draw.rounded_rectangle((bx0, cy + 87, bx0 + fw, cy + 94), radius=3, fill=ORANGE)

    # Bottom verdict strip
    fy0, fy1 = h - 72, h - 18
    _glass_panel(canvas, (28, fy0, w - 28, fy1), radius=14, fill=PANEL_ALT)
    _paste_cat_circle(canvas, background, 60, (fy0 + fy1) // 2, 42, diag.accent_hex)
    draw.text((94, (fy0 + fy1) // 2), fit(diag.card_quote, w - 140, font(16, True)), font=font(16, True), fill=INK, anchor="lm")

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
    # Render 2x supersampled arc for silky smooth anti-aliasing
    scale = 2
    s = (radius * 2 + 24) * scale
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    pad = 12 * scale
    bbox = (pad, pad, s - pad, s - pad)
    width = 14 * scale
    d.arc(bbox, start=135, end=405, fill=(30, 41, 59, 255), width=width)
    frac = max(0.03, min(1.0, value / max_val))
    d.arc(bbox, start=135, end=135 + int(270 * frac), fill=hex_rgba(color, 255), width=width)
    down = layer.resize((s // scale, s // scale), Image.Resampling.LANCZOS)
    canvas.alpha_composite(down, (cx - down.width // 2, cy - down.height // 2))

    draw = ImageDraw.Draw(canvas)
    draw.text((cx, cy - 22), title, font=font(11, True), fill=MUTED, anchor="mm")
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
    w, h = 1240, 760
    canvas = _create_backdrop(background, (w, h), diagnosis.accent_hex)
    draw = ImageDraw.Draw(canvas)

    # Top Identity Hero Panel
    _glass_panel(canvas, (28, 26, w - 28, 178), radius=20, accent_top=diagnosis.accent_hex)
    _paste_cat_circle(canvas, background, 98, 102, 102, diagnosis.accent_hex)

    guild = profile.get("guild") or "Sin gremio (Ronin)"
    ally = profile.get("alliance")
    guild_txt = f"[{ally}] {guild}" if ally else guild
    draw.text((172, 60), fit(profile["name"], 520, font(38, True)), font=font(38, True), fill=INK, anchor="lm")
    draw.text((172, 98), fit(f"{guild_txt} · Albion Américas", 560, font(15)), font=font(15), fill=MUTED, anchor="lm")

    # Archetype + badges row
    bx = 172
    bx += _draw_pill(
        canvas,
        bx,
        136,
        diagnosis.archetype.upper(),
        bg=hex_rgba(diagnosis.accent_hex, 235),
        fg="#080d18",
        size=12,
        height=26,
        pad_x=12,
        anchor="lm",
    ) + 8
    for badge in diagnosis.badges[:3]:
        if bx > w - 340:
            break
        bx += _draw_pill(
            canvas,
            bx,
            136,
            badge,
            bg=(30, 41, 59, 230),
            fg=SUBTLE,
            border=BORDER,
            size=11,
            bold=False,
            height=26,
            pad_x=10,
            anchor="lm",
        ) + 8

    # Right Gauge inside hero / right column
    _glass_panel(canvas, (28, 194, 412, 662), radius=20)
    draw.text((220, 222), "TERMÓMETRO PvP HISTÓRICO", font=font(13, True), fill=diagnosis.accent_hex, anchor="mm")
    ratio = float(profile.get("fame_ratio") or 0)
    gauge_col = GREEN if ratio >= 1.5 else GOLD if ratio >= 1.0 else RED
    _draw_radial_gauge(
        canvas,
        220,
        344,
        88,
        ratio,
        2.5,
        gauge_col,
        "FAME RATIO",
        f"{ratio:.2f}",
        f"{fmt_compact(profile['kill_fame'])} / {fmt_compact(profile['death_fame'])}",
    )

    # ZvZ 30-day block inside left panel
    draw.line((52, 456, 388, 456), fill=BORDER_SOFT, width=1)
    draw.text((52, 480), "HISTORIAL ZvZ (ÚLTIMOS 30 DÍAS)", font=font(12, True), fill=CYAN, anchor="lm")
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
            gx = 52 + (idx % 2) * 172
            gy = 508 + (idx // 2) * 48
            draw.text((gx, gy), k, font=font(11), fill=MUTED, anchor="lm")
            draw.text((gx, gy + 20), v, font=font(18, True), fill=c, anchor="lm")
    else:
        draw.text((220, 560), "Sin batallas grandes (20+p)\nregistradas en los últimos 30 días.", font=font(14), fill=MUTED, anchor="mm", align="center")

    # Right Upper Panel: Fame Distribution Bars (log-scaled so every discipline reads cleanly)
    _glass_panel(canvas, (430, 194, w - 28, 452), radius=20)
    draw.text((454, 222), "PERFIL DE FAMA DE CARRERA", font=font(13, True), fill=GOLD, anchor="lm")
    disciplines = [
        ("Kill Fame (PvP)", profile["kill_fame"], GREEN),
        ("Death Fame (Donado)", profile["death_fame"], RED),
        ("PvE Total", profile["pve_total"], CYAN),
        ("Crafting", profile["crafting_total"], GOLD),
        ("Gathering", profile["gathering_total"], VIOLET),
        ("Pesca + Granja", profile["fishing_fame"] + profile["farming_fame"], ORANGE),
    ]
    max_log = max(1.0, max(math.log10(max(10, val)) for _, val, _ in disciplines))
    by = 252
    for label, val, col in disciplines:
        draw.text((454, by + 10), label, font=font(13, True), fill=SUBTLE, anchor="lm")
        draw.text((w - 52, by + 10), fmt_int(val), font=font(13, True), fill=col, anchor="rm")
        bx0, bx1 = 626, w - 186
        draw.rounded_rectangle((bx0, by + 4, bx1, by + 16), radius=6, fill="#1e293b")
        if val > 0:
            frac = math.log10(max(10, val)) / max_log
            fw = max(10, int((bx1 - bx0) * frac))
            draw.rounded_rectangle((bx0, by + 4, bx0 + fw, by + 16), radius=6, fill=col)
        by += 32

    # Right Lower Panel: PvE Zone Breakdown + Signature Weapons
    _glass_panel(canvas, (430, 468, w - 28, 662), radius=20)
    draw.text((454, 494), "MAPA DE VIDA PvE Y ARSENAL RECIENTE", font=font(13, True), fill=CYAN, anchor="lm")

    pve_b = profile.get("pve_breakdown") or {}
    pve_sum = max(1, sum(pve_b.values()))
    zx0, zy0, zx1, zy1 = 454, 514, w - 52, 534
    zw = zx1 - zx0
    draw.rounded_rectangle((zx0, zy0, zx1, zy1), radius=8, fill="#1e293b")
    ordered_zones = sorted(((k, v) for k, v in pve_b.items() if v > 0), key=lambda kv: -kv[1])
    cur_x = zx0
    for idx, (zname, zval) in enumerate(ordered_zones):
        if cur_x >= zx1:
            break
        seg = max(6, int(zw * (zval / pve_sum)))
        end_x = min(zx1, cur_x + seg) if idx < len(ordered_zones) - 1 else zx1
        if end_x <= cur_x:
            break
        draw.rounded_rectangle((cur_x, zy0, end_x, zy1), radius=6, fill=PVE_ZONE_COLORS.get(zname, MUTED))
        cur_x = end_x + 2
    z_legend = " · ".join(f"{k} {round(v * 100 / pve_sum)}%" for k, v in ordered_zones[:5])
    draw.text((454, 548), fit(z_legend or "Sin PvE registrado", zw, font(11, True)), font=font(11, True), fill=MUTED, anchor="lm")

    # Signature weapon icons strip
    weapons = list(dict.fromkeys(recent_weapons or []))[:6]
    if weapons:
        wx = 454
        for wtype in weapons:
            spec = parse_item_type(wtype)
            _draw_item_tile(canvas, wx, 566, 114, 84, {"Type": wtype, "Quality": 1}, spec.short_name, icons)
            wx += 124
    else:
        draw.text((454, 608), "Sin armas recientes registradas en Gameinfo.", font=font(13), fill=MUTED, anchor="lm")

    # Bottom Verdict Ribbon
    _glass_panel(canvas, (28, 678, w - 28, 736), radius=15, fill=PANEL_ALT)
    draw.rounded_rectangle((28, 688, 35, 726), radius=3, fill=diagnosis.accent_hex)
    draw.text((52, 707), fit(diagnosis.card_quote, w - 100, font(17, True)), font=font(17, True), fill=INK, anchor="lm")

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
    w, h = 1240, 680
    accent = CYAN if diagnosis.winner_name == left_profile["name"] else GOLD if diagnosis.winner_name == right_profile["name"] else VIOLET
    canvas = _create_backdrop(background, (w, h), accent)
    draw = ImageDraw.Draw(canvas)

    # Header
    draw.text((w // 2, 34), "TRIBUNAL DE COMPARACIÓN · CARA A CARA", font=font(13, True), fill=MUTED, anchor="mm")

    # Left & Right Player Headers + Center Cat Referee
    _glass_panel(canvas, (28, 56, 518, 158), radius=18, accent_top=CYAN)
    draw.text((52, 92), fit(left_profile["name"], 350, font(32, True)), font=font(32, True), fill=INK, anchor="lm")
    draw.text((52, 128), fit(left_profile.get("guild") or "Sin gremio", 320, font(14)), font=font(14), fill=CYAN, anchor="lm")
    draw.text((494, 106), str(diagnosis.score_left), font=font(44, True), fill=CYAN, anchor="rm")

    _paste_cat_circle(canvas, background, w // 2, 108, 86, accent)
    _draw_pill(canvas, w // 2, 158, "VS", bg=hex_rgba(accent, 240), fg="#080d18", size=14, height=26, pad_x=14, anchor="mm")

    _glass_panel(canvas, (w - 518, 56, w - 28, 158), radius=18, accent_top=GOLD)
    draw.text((w - 52, 92), fit(right_profile["name"], 350, font(32, True)), font=font(32, True), fill=INK, anchor="rm")
    draw.text((w - 52, 128), fit(right_profile.get("guild") or "Sin gremio", 320, font(14)), font=font(14), fill=GOLD, anchor="rm")
    draw.text((w - 494, 106), str(diagnosis.score_right), font=font(44, True), fill=GOLD, anchor="lm")

    # Tug-of-war metrics panel
    _glass_panel(canvas, (28, 178, w - 28, 594), radius=20)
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

    ry = 208
    mid = w // 2
    half_bar = 350
    for label, lv, rv, ltxt, rtxt in rows:
        draw.text((mid, ry), label, font=font(12, True), fill=MUTED, anchor="mm")
        draw.text((mid - half_bar - 18, ry + 26), ltxt, font=font(17, True), fill=CYAN if lv >= rv else SUBTLE, anchor="rm")
        draw.text((mid + half_bar + 18, ry + 26), rtxt, font=font(17, True), fill=GOLD if rv >= lv else SUBTLE, anchor="lm")

        top_v = max(1e-6, lv, rv)
        # Left bar grows right-to-left from center
        draw.rounded_rectangle((mid - half_bar, ry + 18, mid - 8, ry + 34), radius=6, fill="#1e293b")
        lw = max(8, int((half_bar - 8) * (lv / top_v))) if lv > 0 else 0
        if lw:
            draw.rounded_rectangle((mid - 8 - lw, ry + 18, mid - 8, ry + 34), radius=6, fill=CYAN)

        # Right bar grows left-to-right from center
        draw.rounded_rectangle((mid + 8, ry + 18, mid + half_bar, ry + 34), radius=6, fill="#1e293b")
        rw = max(8, int((half_bar - 8) * (rv / top_v))) if rv > 0 else 0
        if rw:
            draw.rounded_rectangle((mid + 8, ry + 18, mid + 8 + rw, ry + 34), radius=6, fill=GOLD)
        ry += 64

    # Bottom Verdict Ribbon
    _glass_panel(canvas, (28, 608, w - 28, 662), radius=14, fill=PANEL_ALT)
    draw.rounded_rectangle((28, 617, 35, 653), radius=3, fill=accent)
    draw.text((52, 635), fit(diagnosis.card_quote, w - 100, font(17, True)), font=font(17, True), fill=INK, anchor="lm")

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
    awards_h = 112 if shown_awards else 0
    row_h = 68
    h = 148 + awards_h + max(1, len(rows)) * (row_h + 10) + 64
    canvas = _create_backdrop(background, (w, h), accent)
    draw = ImageDraw.Draw(canvas)

    draw.text((28, 38), "OBSERVATORIO SATÍRICO · ALBION AMÉRICAS", font=font(12, True), fill=accent, anchor="lm")
    draw.text((28, 72), fit(title, 960, font(32, True)), font=font(32, True), fill=INK, anchor="lm")
    draw.text((28, 106), fit(subtitle, 960, font(14)), font=font(14), fill=MUTED, anchor="lm")
    _paste_cat_circle(canvas, background, w - 66, 68, 74, accent)

    cur_y = 134
    if shown_awards:
        aw = (w - 56 - 12 * (len(shown_awards) - 1)) // len(shown_awards)
        ax = 28
        for idx, (award_title, winner, metric) in enumerate(shown_awards):
            acol = SERIES_PALETTE[idx % len(SERIES_PALETTE)]
            # Strip leading emoji for crisp font rendering in Pillow
            clean_title = award_title.encode("latin-1", "ignore").decode("latin-1").strip() or award_title
            _glass_panel(canvas, (ax, cur_y, ax + aw, cur_y + 96), radius=15, fill=PANEL_ALT, accent_top=acol)
            draw.text((ax + 16, cur_y + 24), fit(clean_title.upper(), aw - 32, font(11, True)), font=font(11, True), fill=acol, anchor="lm")
            draw.text((ax + 16, cur_y + 52), fit(winner, aw - 32, font(21, True)), font=font(21, True), fill=INK, anchor="lm")
            draw.text((ax + 16, cur_y + 77), fit(metric, aw - 32, font(12)), font=font(12), fill=MUTED, anchor="lm")
            ax += aw + 12
        cur_y += awards_h

    max_primary = max(1, max((float(r.get("score") or 0) for r in rows), default=1))
    for idx, row in enumerate(rows):
        ry = cur_y + idx * (row_h + 10)
        rcol = GOLD if idx == 0 else CYAN if idx == 1 else GREEN if idx == 2 else "#64748b"
        _glass_panel(canvas, (28, ry, w - 28, ry + row_h), radius=14, fill=PANEL_ALT)
        draw.text((54, ry + row_h // 2), f"#{idx + 1}", font=font(20, True), fill=rcol, anchor="mm")

        # Optional weapon icon
        name_x = 88
        if row.get("weapon"):
            icon_bytes = icons.get((row["weapon"], 1))
            if icon_bytes:
                try:
                    with Image.open(BytesIO(icon_bytes)) as opened:
                        tile = opened.convert("RGBA").resize((46, 46), Image.Resampling.LANCZOS)
                    canvas.alpha_composite(tile, (82, ry + 11))
                    name_x = 140
                except OSError:
                    pass

        draw.text((name_x, ry + 24), fit(row["name"], 240, font(20, True)), font=font(20, True), fill=INK, anchor="lm")
        draw.text((name_x, ry + 48), fit(row.get("sub") or "", 300, font(12)), font=font(12), fill=MUTED, anchor="lm")

        # Center bar
        bx0, bx1 = 440, 810
        draw.rounded_rectangle((bx0, ry + 26, bx1, ry + 42), radius=7, fill="#1e293b")
        score = float(row.get("score") or 0)
        if score > 0:
            fw = max(10, int((bx1 - bx0) * (score / max_primary)))
            draw.rounded_rectangle((bx0, ry + 26, bx0 + fw, ry + 42), radius=7, fill=row.get("bar_color") or rcol)

        # Right metrics + badge
        draw.text((w - 48, ry + 24), fit(row.get("metric_top") or "", 410, font(16, True)), font=font(16, True), fill=INK, anchor="rm")
        draw.text((w - 48, ry + 48), fit(row.get("metric_bottom") or "", 410, font(12, True)), font=font(12, True), fill=row.get("badge_color") or SUBTLE, anchor="rm")

    draw.text((28, h - 26), f"Botmeh · Auditoría de los {len(rows)} jugadores seguidos en Albion Américas", font=font(12), fill=MUTED, anchor="lm")
    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_application_emoji_assets(background: Path) -> dict[str, bytes]:
    """Synthesizes crisp 128x128 transparent PNG emojis for Discord Application Emojis."""
    assets: dict[str, bytes] = {}
    size = 128

    # 1. Signature eyebrow cat circular badge from killbotfoto.jpg (2x supersampled)
    try:
        hi = size * 2
        with Image.open(background) as opened:
            photo = opened.convert("RGBA")
        w, h = photo.size
        crop = photo.crop((0, int(h * 0.03), w, min(h, int(h * 0.03) + w)))
        cat = ImageOps.fit(crop, (hi - 16, hi - 16), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (hi - 16, hi - 16), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, hi - 17, hi - 17), fill=255)
        img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
        img.paste(cat, (8, 8), mask)
        ImageDraw.Draw(img).ellipse((6, 6, hi - 7, hi - 7), outline=hex_rgba(GOLD, 255), width=10)
        smooth = img.resize((size, size), Image.Resampling.LANCZOS)
        buf = BytesIO()
        smooth.save(buf, format="PNG")
        assets["botmeh_gato"] = buf.getvalue()
    except OSError:
        pass

    # 2. Geometric emblem badges (rendered 2x supersampled)
    specs = (
        ("botmeh_fame", "#fbbf24", "F"),
        ("botmeh_silver", "#38bdf8", "S"),
        ("botmeh_kill", "#34d399", "K"),
        ("botmeh_death", "#fb7185", "X"),
        ("botmeh_tourist", "#c084fc", "0"),
    )
    for name, color, glyph in specs:
        s = size * 2
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((12, 12, s - 12, s - 12), radius=56, fill=(15, 23, 42, 245), outline=hex_rgba(color, 255), width=14)
        d.text((s // 2, s // 2 + 4), glyph, font=font(118, True), fill=color, anchor="mm")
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

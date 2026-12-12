import asyncio
import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from albion import AlbionClient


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
WIDTH, HEIGHT = 1060, 590
INK = "#f6f8fb"
SUBTLE = "#b4c0d2"
GREEN = "#78e4b1"
RED = "#ff9e9e"
GOLD = "#ffcd7c"


def format_number(number: int) -> str:
    return f"{number:,}".replace(",", ".")


def combat_style(event: dict, players: dict[str, str]) -> tuple[str, str]:
    killer_tracked = event["Killer"]["Id"] in players
    victim_tracked = event["Victim"]["Id"] in players
    if killer_tracked and victim_tracked:
        return "KILL Y MUERTE", GOLD
    if victim_tracked:
        return "MUERTE", RED
    return "KILL", GREEN


@lru_cache(maxsize=24)
def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    files = ("DejaVuSans-Bold.ttf", "arialbd.ttf") if bold else ("DejaVuSans.ttf", "arial.ttf")
    for filename in files:
        try:
            return ImageFont.truetype(filename, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def fit(text: str, width: int, typeface: ImageFont.FreeTypeFont) -> str:
    if typeface.getlength(text) <= width:
        return text
    while text and typeface.getlength(text + "…") > width:
        text = text[:-1]
    return text + "…"


def equipment_key(item: dict) -> tuple[str, int]:
    return item["Type"], item.get("Quality", 1)


def draw_fighter(
    canvas: Image.Image, x: int, caption: str, color: str, fighter: dict, icons: dict
) -> None:
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((x, 91, x + 302, 563), radius=20, fill="#121a29", outline="#344156", width=2)
    draw.text((x + 19, 119), caption, font=font(17, True), fill=color, anchor="lm")
    draw.text(
        (x + 19, 153), fit(fighter["Name"], 264, font(31, True)), font=font(31, True), fill=INK, anchor="lm"
    )
    if fighter["GuildName"]:
        draw.text(
            (x + 19, 183),
            fit(fighter["GuildName"], 192, font(14)),
            font=font(14),
            fill=SUBTLE,
            anchor="lm",
        )
    if fighter["AverageItemPower"]:
        draw.text(
            (x + 281, 183), f'IP {fighter["AverageItemPower"]}', font=font(14, True), fill=INK, anchor="rm"
        )
    draw.line((x + 19, 205, x + 283, 205), fill="#334157")

    for slot, label, col, row in SLOTS:
        sx = x + 19 + col * 91
        sy = 219 + row * 79
        draw.rounded_rectangle((sx, sy, sx + 80, sy + 70), radius=9, fill="#1e293c", outline="#354159")
        item = fighter["Equipment"].get(slot)
        icon = icons.get(equipment_key(item)) if item else None
        if icon:
            try:
                with Image.open(BytesIO(icon)) as opened:
                    tile = opened.convert("RGBA").resize((54, 54), Image.Resampling.LANCZOS)
                canvas.paste(tile, (sx + 13, sy + 2), tile)
            except OSError:
                icon = None
        if not icon:
            tier = re.match(r"T(\d).*?(@\d)?$", item["Type"]) if item else None
            tier_label = f'{tier[1]}.{tier[2][1:]}' if tier and tier[2] else f"T{tier[1]}" if tier else "—"
            draw.text((sx + 40, sy + 29), tier_label, font=font(17, True), fill=SUBTLE, anchor="mm")
        draw.text((sx + 40, sy + 59), label, font=font(12), fill=INK, anchor="mm")


def render_card(event: dict, players: dict[str, str], background: Path, icons: dict) -> bytes:
    title, accent = combat_style(event, players)
    with Image.open(background) as opened:
        photo = opened.convert("RGB")
    backdrop = ImageOps.fit(photo, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
    canvas = Image.blend(backdrop, Image.new("RGB", (WIDTH, HEIGHT), "#0c1423"), 0.89)
    draw = ImageDraw.Draw(canvas)
    draw.text((24, 46), "ALBION AMÉRICAS", font=font(17, True), fill=SUBTLE, anchor="lm")
    draw.text((WIDTH // 2, 46), title, font=font(43, True), fill=accent, anchor="mm")
    draw.text(
        (WIDTH - 24, 46), f"#{event['EventId']}", font=font(17), fill=SUBTLE, anchor="rm"
    )

    portrait_size = (244, 382)
    portrait = ImageOps.fit(photo, portrait_size, method=Image.Resampling.LANCZOS)
    mask = Image.new("L", portrait_size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 243, 381), radius=18, fill=255)
    canvas.paste(portrait, ((WIDTH - 244) // 2, 91), mask)
    draw.rounded_rectangle((408, 91, 651, 472), radius=18, outline="#3d4859", width=2)
    draw.rounded_rectangle((387, 491, 673, 563), radius=16, fill="#121a29", outline="#344156", width=2)
    draw.text((530, 511), "FAMA PvP", font=font(14, True), fill=SUBTLE, anchor="mm")
    draw.text(
        (530, 538),
        format_number(event["TotalVictimKillFame"]),
        font=font(28, True),
        fill=INK,
        anchor="mm",
    )

    draw_fighter(canvas, 24, "ASESINO", GREEN, event["Killer"], icons)
    draw_fighter(canvas, 734, "VÍCTIMA", RED, event["Victim"], icons)
    buffer = BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


class KillCards:
    def __init__(self, client: AlbionClient, background: Path, players: dict[str, str]):
        self.client = client
        self.background = background
        self.players = players

    async def build(self, event: dict) -> bytes:
        keys = {
            equipment_key(fighter["Equipment"][slot])
            for fighter in (event["Killer"], event["Victim"])
            for slot, _, _, _ in SLOTS
            if slot in fighter["Equipment"]
        }
        ordered = sorted(keys)
        icons = await asyncio.gather(*(self.client.item_icon(*key) for key in ordered))
        return await asyncio.to_thread(
            render_card, event, self.players, self.background, dict(zip(ordered, icons, strict=True))
        )

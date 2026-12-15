from __future__ import annotations

import gzip
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


ASSETS_DIR = Path(__file__).resolve().parent / "assets"
CATALOG_PATH = ASSETS_DIR / "items_es.json.gz"

QUALITY_NAMES: dict[int, str] = {
    0: "Normal",
    1: "Normal",
    2: "Bueno",
    3: "Sobresaliente",
    4: "Excelente",
    5: "Obra Maestra",
}

QUALITY_SHORT: dict[int, str] = {
    0: "N",
    1: "N",
    2: "B",
    3: "S",
    4: "E",
    5: "OM",
}

QUALITY_COLORS: dict[int, str] = {
    0: "#64748b",
    1: "#94a3b8",
    2: "#60a5fa",
    3: "#c084fc",
    4: "#fb923c",
    5: "#facc15",
}

ENCHANT_COLORS: dict[int, str] = {
    0: "#475569",
    1: "#34d399",
    2: "#38bdf8",
    3: "#c084fc",
    4: "#fbbf24",
}

TIER_SUFFIX_RE = re.compile(
    r"\s+del\s+(?:principiante|novato|iniciado|adepto|experto|maestro|gran maestro|anciano)$",
    re.IGNORECASE,
)
ITEM_CODE_RE = re.compile(r"^T(\d)_([A-Z0-9_]+?)(?:@([0-4]))?$")

GATHERING_TOKENS = (
    "_TOOL_",
    "_GATHERER_",
    "HARVESTER",
    "MINER",
    "QUARRIER",
    "LUMBERJACK",
    "SKINNER",
    "FISHER",
    "BACKPACK_GATHERER",
)

WEAPON_FAMILIES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("HOLYSTAFF", "NATURESTAFF"), "Healer", "Sanador"),
    (("MACE", "HAMMER", "QUARTERSTAFF", "SHAPESHIFTER_EARTH", "DUALMACE"), "Tank", "Tanque"),
    (("ARCANESTAFF", "ENIGMATIC", "LOCUS", "OCCULT", "ROOTBOUND"), "Support", "Soporte"),
    (("BOW", "CROSSBOW", "FIRESTAFF", "FROSTSTAFF", "CURSEDSTAFF", "GLACIALSTAFF"), "Ranged", "Distancia"),
    (
        (
            "AXE",
            "SWORD",
            "SPEAR",
            "DAGGER",
            "KNUCKLES",
            "SCYTHE",
            "HALBERD",
            "GLAIVE",
            "CLAYMORE",
            "DUALSWORD",
            "SHAPESHIFTER",
            "WARGLOVES",
        ),
        "Melee",
        "Cuerpo a cuerpo",
    ),
)

SLOT_LABELS_ES: dict[str, str] = {
    "MainHand": "Arma",
    "OffHand": "Secundaria",
    "Head": "Cabeza",
    "Armor": "Pecho",
    "Shoes": "Botas",
    "Cape": "Capa",
    "Bag": "Bolsa",
    "Mount": "Montura",
    "Potion": "Poción",
    "Food": "Comida",
}

KILL_AREA_LABELS_ES: dict[str, str] = {
    "OPEN_WORLD": "Mundo Abierto",
    "BLACK_ZONE": "Zona Negra",
    "OUTLANDS": "Tierras Lejanas",
    "HELLGATE": "Hellgate",
    "CORRUPTED_DUNGEON": "Mazmorra Corrupta",
    "MISTS": "Las Nieblas",
    "AVALON": "Caminos de Avalon",
    "ARENA": "Arena",
    "CRYSTAL_LEAGUE": "Liga de Cristal",
    "DEPTHS": "Profundidades",
}


@dataclass(frozen=True)
class ItemSpec:
    item_type: str
    base_id: str
    tier: int | None
    enchant: int
    tier_code: str
    name: str
    short_name: str


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, str]:
    if not CATALOG_PATH.exists():
        return {}
    try:
        return json.loads(gzip.decompress(CATALOG_PATH.read_bytes()).decode("utf-8"))
    except (OSError, ValueError):
        return {}


def _fallback_name(base_id: str) -> str:
    cleaned = re.sub(r"^T\d_", "", base_id)
    cleaned = re.sub(r"^(?:2H|MAIN|OFF)_", "", cleaned)
    parts = [part.capitalize() for part in cleaned.split("_") if part and part not in {"SET1", "SET2", "SET3"}]
    return " ".join(parts) or base_id


def parse_item_type(item_type: str | None) -> ItemSpec:
    if not item_type:
        return ItemSpec("", "", None, 0, "—", "Sin objeto", "—")
    match = ITEM_CODE_RE.match(item_type)
    if match:
        tier = int(match.group(1))
        base_id = f"T{tier}_{match.group(2)}"
        enchant = int(match.group(3) or 0)
        tier_code = f"T{tier}.{enchant}" if enchant else f"T{tier}"
    else:
        base_id = item_type.split("@", 1)[0]
        enchant = int(item_type.split("@", 1)[1]) if "@" in item_type and item_type.split("@", 1)[1].isdigit() else 0
        tier = None
        tier_code = f".{enchant}" if enchant else "—"
    catalog = load_catalog()
    stripped_level = re.sub(r"_LEVEL[1-4]$", "", base_id)
    name = catalog.get(base_id) or catalog.get(stripped_level) or _fallback_name(stripped_level)
    short_name = TIER_SUFFIX_RE.sub("", name).strip() or name
    return ItemSpec(
        item_type=item_type,
        base_id=base_id,
        tier=tier,
        enchant=enchant,
        tier_code=tier_code,
        name=name,
        short_name=short_name,
    )


def quality_name(quality: int | None) -> str:
    return QUALITY_NAMES.get(int(quality or 1), "Normal")


def quality_short(quality: int | None) -> str:
    return QUALITY_SHORT.get(int(quality or 1), "N")


def quality_color(quality: int | None) -> str:
    return QUALITY_COLORS.get(int(quality or 1), QUALITY_COLORS[1])


def enchant_color(enchant: int | None) -> str:
    return ENCHANT_COLORS.get(int(enchant or 0), ENCHANT_COLORS[0])


def format_item_compact(item_type: str | None, quality: int | None = 1, count: int = 1) -> str:
    if not item_type:
        return "—"
    spec = parse_item_type(item_type)
    prefix = f"x{count} " if count and count > 1 else ""
    q = int(quality or 1)
    q_tag = f" [{quality_short(q)}]" if q >= 3 else ""
    return f"{prefix}{spec.tier_code} {spec.short_name}{q_tag}".strip()


def format_item_full(item_type: str | None, quality: int | None = 1, count: int = 1) -> str:
    if not item_type:
        return "Vacío"
    spec = parse_item_type(item_type)
    prefix = f"{count}× " if count and count > 1 else ""
    q = int(quality or 1)
    q_tag = f" ({quality_name(q)})" if q >= 2 else ""
    return f"{prefix}**{spec.tier_code}** {spec.short_name}{q_tag}".strip()


def is_gathering_item(item_type: str | None) -> bool:
    if not item_type:
        return False
    upper = item_type.upper()
    return any(token in upper for token in GATHERING_TOKENS)


def classify_weapon_role(item_type: str | None) -> tuple[str, str]:
    if not item_type:
        return "Desarmado", "Sin arma"
    upper = item_type.upper()
    if is_gathering_item(upper):
        return "Recolector", "Recolector"
    for tokens, role_key, role_es in WEAPON_FAMILIES:
        if any(token in upper for token in tokens):
            return role_key, role_es
    return "DPS", "Combate"


def kill_area_label(area: str | None) -> str:
    if not area:
        return "Albion Américas"
    key = area.strip().upper()
    return KILL_AREA_LABELS_ES.get(key, area.replace("_", " ").title())

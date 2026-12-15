from __future__ import annotations

from dataclasses import dataclass

from items_catalog import (
    classify_weapon_role,
    is_gathering_item,
    kill_area_label,
    parse_item_type,
)


def fmt_int(value: int | float) -> str:
    return f"{int(round(value)):,}".replace(",", ".")


def fmt_compact(value: int | float) -> str:
    n = float(value)
    abs_n = abs(n)
    if abs_n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f}B"
    if abs_n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if abs_n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(int(round(n)))


def _pick(seed: int, options: tuple[str, ...]) -> str:
    return options[abs(seed) % len(options)]


@dataclass(frozen=True)
class CombatDiagnosis:
    outcome: str  # kill | death | betrayal | squad_kill
    title: str
    accent_hex: str
    stamp: str
    tags: tuple[str, ...]
    meh_score: int
    meh_label: str
    headline: str
    chronicle: str
    card_quote: str
    should_spoiler: bool
    poll_question: str
    poll_options: tuple[str, ...]


@dataclass(frozen=True)
class BattleDiagnosis:
    stamp: str
    accent_hex: str
    headline: str
    chronicle: str
    card_quote: str
    tourists: tuple[str, ...]
    squad_mvp: str | None
    player_badges: dict[str, str]
    poll_question: str
    poll_options: tuple[str, ...]


@dataclass(frozen=True)
class ProfileDiagnosis:
    archetype: str
    accent_hex: str
    badges: tuple[str, ...]
    roast: str
    card_quote: str


@dataclass(frozen=True)
class DuelDiagnosis:
    winner_name: str | None
    score_left: int
    score_right: int
    verdict: str
    card_quote: str


def _has_gathering_loadout(fighter: dict) -> bool:
    for item in (fighter.get("Equipment") or {}).values():
        if item and is_gathering_item(item.get("Type")):
            return True
    tools = sum(1 for item in (fighter.get("Inventory") or []) if is_gathering_item(item.get("Type")))
    return tools >= 3


def _tracked_assisters(event: dict, players: dict[str, str]) -> list[str]:
    killer_id = (event.get("Killer") or {}).get("Id")
    victim_id = (event.get("Victim") or {}).get("Id")
    names = []
    for actor in event.get("Participants") or []:
        pid = actor.get("Id")
        if pid in players and pid not in (killer_id, victim_id):
            names.append(players[pid])
    return names


def diagnose_combat(
    event: dict,
    players: dict[str, str],
    *,
    roast_level: str = "acido",
    streak: dict | None = None,
    spoiler_humiliation: bool = False,
) -> CombatDiagnosis:
    killer = event.get("Killer") or {}
    victim = event.get("Victim") or {}
    killer_id = killer.get("Id")
    victim_id = victim.get("Id")
    killer_name = killer.get("Name") or "Desconocido"
    victim_name = victim.get("Name") or "Desconocido"
    killer_tracked = killer_id in players
    victim_tracked = victim_id in players
    tracked_allies = _tracked_assisters(event, players)

    event_id = int(event.get("EventId") or 0)
    fame = int(event.get("TotalVictimKillFame") or 0)
    killer_ip = int(killer.get("AverageItemPower") or 0)
    victim_ip = int(victim.get("AverageItemPower") or 0)
    ip_diff = killer_ip - victim_ip if killer_ip and victim_ip else 0
    num_parts = max(1, int(event.get("NumberOfParticipants") or len(event.get("Participants") or []) or 1))
    area = kill_area_label(event.get("KillArea"))

    valuation = event.get("Valuation") or {}
    victim_loss = int(valuation.get("total_victim_loss") or 0)
    victim_bag = int(valuation.get("victim_bag") or 0)
    inv_count = len(victim.get("Inventory") or [])

    killer_weapon = parse_item_type(((killer.get("Equipment") or {}).get("MainHand") or {}).get("Type"))
    victim_weapon = parse_item_type(((victim.get("Equipment") or {}).get("MainHand") or {}).get("Type"))
    victim_gatherer = _has_gathering_loadout(victim)
    participants = event.get("Participants") or []
    total_dmg = sum(int(p.get("DamageDone") or 0) for p in participants)
    killer_dmg = next(
        (int(p.get("DamageDone") or 0) for p in participants if p.get("Id") == killer_id),
        total_dmg,
    )
    killer_share = round((killer_dmg / total_dmg) * 100) if total_dmg > 0 else 100

    # 1. Determine base outcome & palette
    if killer_tracked and victim_tracked:
        outcome = "betrayal"
        title = "TRAICIÓN EN FAMILIA"
        accent_hex = "#fbbf24"
    elif victim_tracked:
        outcome = "death"
        title = "MUERTE"
        accent_hex = "#fb7185"
    elif tracked_allies:
        outcome = "squad_kill"
        title = "KILL EN ESCUADRÓN"
        accent_hex = "#38bdf8"
    else:
        outcome = "kill"
        title = "KILL"
        accent_hex = "#34d399"

    # 2. Contextual tags & dramatic stamp
    tags: list[str] = [area]
    stamp = f"{num_parts}v1" if num_parts > 1 else "1v1 HONOR"

    if outcome == "betrayal":
        stamp = "FUEGO AMIGO"
        tags.append("Traición interna")
    elif outcome == "death":
        if num_parts == 1 and ip_diff <= -100:
            stamp = "HUMILLACIÓN 1v1"
            tags.append(f"Murió con +{abs(ip_diff)} IP de ventaja")
        elif num_parts == 1:
            stamp = "CAÍDA 1v1"
            tags.append("Sin excusa de zerg")
        elif num_parts >= 8:
            stamp = f"ZERGADA {num_parts}v1"
            tags.append(f"Atropello de {num_parts} personas")
        elif num_parts >= 4:
            stamp = f"EMBOSCADA {num_parts}v1"
            tags.append(f"Gankeado entre {num_parts}")
        else:
            stamp = f"CAÍDA {num_parts}v1"
            tags.append(f"Superado {num_parts}v1")
    else:
        if victim_gatherer:
            stamp = "CAZA RECOLECTOR"
            tags.append("Víctima con pala")
        elif num_parts == 1 and ip_diff <= -120:
            stamp = "DAVID VS GOLIAT"
            tags.append(f"Hazaña con -{abs(ip_diff)} IP")
        elif num_parts == 1 and ip_diff >= 180:
            stamp = f"IP DIFF +{ip_diff}"
            tags.append(f"Abuso de +{ip_diff} IP")
        elif num_parts == 1:
            stamp = "1v1 CON HONOR"
            tags.append("Duelo limpio")
        elif tracked_allies:
            stamp = f"ESCUADRÓN {num_parts}v1"
            tags.append(f"Combo con {', '.join(tracked_allies[:2])}")
        elif num_parts >= 5:
            stamp = f"RATADA {num_parts}v1"
            tags.append(f"Fueron {num_parts} contra 1")
        else:
            stamp = f"CACEÍA {num_parts}v1"

    if victim_loss >= 1_500_000 or fame >= 1_000_000:
        tags.append("Piñata millonaria")
        if outcome == "death" and num_parts <= 3:
            stamp = "DONACIÓN VIP"
        elif outcome != "death" and stamp not in ("FUEGO AMIGO", "DAVID VS GOLIAT"):
            stamp = "GOLPE AL BANCO"
    elif victim_ip and victim_ip < 950:
        tags.append("Set de presupuesto")

    if victim_bag >= 250_000:
        tags.append(f"Mochila jugosa ({fmt_compact(victim_bag)})")
    elif inv_count == 0:
        tags.append("Mochila vacía")

    # Streak detection
    streak_note = ""
    if streak:
        if outcome == "death" and streak.get("death_streak", 0) >= 3:
            ds = streak["death_streak"]
            tags.append(f"EN TILT ({ds} seguidas)")
            streak_note = f" Alerta clínica: lleva {ds} muertes al hilo sin respirar."
        elif outcome in ("kill", "squad_kill") and streak.get("kill_streak", 0) >= 3:
            ks = streak["kill_streak"]
            tags.append(f"RACHA ×{ks}")
            streak_note = f" Viene encendido con racha de {ks} kills consecutivas."

    # 3. Compute Meh-ómetro / Humiliation Index (0-100)
    if outcome == "death":
        score = 35
        if num_parts == 1:
            score += 25
        elif num_parts >= 6:
            score -= 10
        if ip_diff <= -150:
            score += 30
        elif ip_diff <= -50:
            score += 15
        if victim_loss >= 1_500_000 or fame >= 800_000:
            score += 20
        elif victim_loss >= 500_000 or fame >= 250_000:
            score += 10
        if streak and streak.get("death_streak", 0) >= 3:
            score += 15
        meh_score = max(12, min(100, score))
        meh_label = "ÍNDICE DE HUMILLACIÓN"
    elif outcome == "betrayal":
        meh_score = 99
        meh_label = "NIVEL DE DRAMA"
    else:
        score = 62
        if num_parts == 1:
            score += 18
        if ip_diff <= -120:
            score += 20
        if num_parts >= 5:
            score -= 24
        if ip_diff >= 200:
            score -= 18
        if victim_gatherer:
            score -= 22
        if killer_share < 35 and num_parts > 1:
            score -= 15
        if victim_loss >= 1_000_000 or fame >= 500_000:
            score += 12
        meh_score = max(10, min(100, score))
        meh_label = "ÍNDICE DE RESPETO"

    # 4. Craft satirical copy scaled by roast_level
    acid = roast_level == "despiadado"
    soft = roast_level == "suave"
    loss_phrase = (
        f" dejando **{fmt_compact(victim_loss)}** de silver sobre el pavimento"
        if victim_loss > 0
        else f" regalando **{fmt_int(fame)}** de fama PvP"
    )
    weapon_phrase = (
        f" con **{killer_weapon.tier_code} {killer_weapon.short_name}**"
        if killer_weapon.item_type
        else ""
    )

    if outcome == "betrayal":
        headline = f"Traición interna: {killer_name} mandó al suelo a {victim_name}"
        chronicle = (
            f"El gato ni parpadeó. **{killer_name}** ejecutó a su propio compa **{victim_name}**{weapon_phrase}{loss_phrase}. "
            + (
                "Se recomienda cancelar la invitación al asado y revisar los permisos del cofre del gremio."
                if not soft
                else "Un malentendido amistoso digno de revisión en el canal de voz."
            )
        )
        card_quote = f"Fuego amigo detectado: {killer_name} le cobró impuestos internos a {victim_name}."
    elif outcome == "death":
        if num_parts == 1 and ip_diff <= -80:
            headline = f"Autopsia urgente: {victim_name} perdió teniendo +{abs(ip_diff)} IP"
            quotes = (
                f"{victim_name} llevó {victim_ip} IP y aún así se fue a dormir contra {killer_ip} IP.",
                f"Más IP, menos manos: {victim_name} donó el set en un 1v1 con ventaja.",
            ) if not soft else (
                f"{victim_name} cayó en un 1v1 exigente pese a la ventaja de IP.",
            )
            chronicle = (
                f"**{victim_name}** llevaba **{victim_ip} IP** contra los **{killer_ip} IP** de **{killer_name}**{weapon_phrase} "
                f"y terminó mirando el botón de reaparecer{loss_phrase}. "
                + (
                    "Aquí ni el lag de 400ms ni la abuela desconectando el módem salvan el expediente."
                    if acid
                    else "El tribunal solicita explicación por escrito antes de cerrar el acta."
                    if not soft
                    else "Combate intenso con desenlace inesperado para las apuestas."
                )
                + streak_note
            )
        elif num_parts >= 5:
            headline = f"Masacre sin piedad: {num_parts} enemigos cayeron sobre {victim_name}"
            quotes = (
                f"Lo rodearon {num_parts} jugadores; ni con alas salía vivo de ese callejón.",
                f"Comité de bienvenida de {num_parts}v1 para {victim_name}. F en el chat.",
            )
            chronicle = (
                f"**{victim_name}** ({victim_ip or '?'} IP) se topó con un sindicato de **{num_parts} jugadores** "
                f"encabezado por **{killer_name}**{weapon_phrase}{loss_phrase}. "
                + (
                    "Esta vez el gato concede atenuante por atropello masivo, aunque caminar solo por ahí tampoco grita genio táctico."
                    if not soft
                    else "Desventaja numérica imposible de remontar en solitario."
                )
                + streak_note
            )
        elif victim_loss >= 1_000_000 or fame >= 500_000:
            headline = f"Donación benéfica: {victim_name} soltó una fortuna"
            quotes = (
                f"{victim_name} activó modo piñata premium y financió el mes de {killer_name}.",
                f"El banco de Albion agradece la transferencia involuntaria de {victim_name}.",
            ) if not soft else (
                f"Baja costosa para {victim_name} frente a {killer_name}.",
            )
            chronicle = (
                f"**{victim_name}** salió a pasear un set de lujo y **{killer_name}** (entre {num_parts}) le cobró peaje completo{loss_phrase}. "
                + (
                    "La economía del servidor agradece tan generosa donación directa sin intermediarios."
                    if not soft
                    else "Una pérdida pesada que dolerá al reequiparse en ciudad."
                )
                + streak_note
            )
        else:
            headline = f"{victim_name} besó la lona frente a {killer_name}"
            quotes = (
                f"{victim_name} comprobó en carne propia cuánto pega {killer_weapon.short_name}.",
                f"Otro ticket de vuelta a ciudad para {victim_name}. El gato toma nota.",
                f"Veredicto preliminar: {victim_name} donó fama a la causa.",
            ) if not soft else (
                f"{victim_name} cayó ante {killer_name} en {area}.",
            )
            chronicle = (
                f"**{victim_name}** ({victim_ip or '?'} IP con {victim_weapon.short_name}) fue despachado por **{killer_name}**{weapon_phrase} "
                f"en un {num_parts}v1{loss_phrase}. "
                + (
                    "El gato levanta la ceja y apunta el incidente en la carpeta de 'prometió que no moría hoy'."
                    if not soft
                    else "A rearmar el set y buscar revancha."
                )
                + streak_note
            )
        card_quote = _pick(event_id, quotes)
    else:
        if victim_gatherer:
            headline = f"Operación contra la clase obrera: {killer_name} cazó a un recolector"
            quotes = (
                f"{killer_name} demostró valentía incomparable desmontando a un trabajador con pico.",
                f"Sindicato de recolectores en alerta: {killer_name} confiscó herramientas.",
            ) if not soft else (
                f"{killer_name} interceptó una ruta de recolección en {area}.",
            )
            chronicle = (
                f"**{killer_name}** interceptó a **{victim_name}** en plena jornada laboral de recolección{loss_phrase}. "
                + (
                    "Cero riesgo, cien por ciento espíritu capitalista de Albion: el gato aprueba con ceja sospechosa."
                    if not soft
                    else "Botín de campo asegurado en territorio hostil."
                )
                + streak_note
            )
        elif num_parts == 1 and ip_diff <= -100:
            headline = f"Hazaña real: {killer_name} tumbó a un gigante (+{abs(ip_diff)} IP)"
            quotes = (
                f"Con -{abs(ip_diff)} IP y puro colmillo: {killer_name} le dio cátedra a {victim_name}.",
                f"El gato baja la ceja por primera vez: tremendo 1v1 de {killer_name}.",
            )
            chronicle = (
                f"**{killer_name}** ({killer_ip} IP{weapon_phrase}) se impuso en un **1v1 limpio** contra **{victim_name}** ({victim_ip} IP){loss_phrase}. "
                + "Por una vez el expediente registra manos reales y no excusas."
                + streak_note
            )
        elif tracked_allies:
            allies_str = ", ".join(tracked_allies[:3])
            headline = f"Operativo del escuadrón: {killer_name} + {allies_str} cazaron a {victim_name}"
            quotes = (
                f"Trabajo en equipo: {killer_name} ({killer_share}% daño) y {allies_str} cerraron el trato.",
                f"Combo del escuadrón ({num_parts}v1): {victim_name} no vio por dónde le llovió.",
            )
            chronicle = (
                f"**{killer_name}** ({killer_share}% del daño{weapon_phrase}) coordinó emboscada junto a **{allies_str}** "
                f"para evaporar a **{victim_name}**{loss_phrase}. "
                + (
                    "Si el botín no se reparte parejo, el tribunal abre causa por estafa."
                    if not soft
                    else "Ejecución coordinada del escuadrón en " + area + "."
                )
                + streak_note
            )
        elif num_parts >= 5:
            headline = f"Cacería en manada ({num_parts}v1): {killer_name} dio el golpe final"
            quotes = (
                f"{num_parts} jugadores para bajar a 1. {killer_name} puso el {killer_share}% del daño y se llevó la foto.",
                f"Kill certificado por la Asociación de Ratas Anónimas ({num_parts}v1).",
            ) if not soft else (
                f"{killer_name} remató a {victim_name} con apoyo de {num_parts - 1} aliados.",
            )
            chronicle = (
                f"**{killer_name}** puso el **{killer_share}% del daño**{weapon_phrase} dentro de una fiesta de **{num_parts} personas** "
                f"sobre el pobre **{victim_name}**{loss_phrase}. "
                + (
                    "¿Honor? Ninguno. ¿Fama gratis para la foto del killboard? Toda."
                    if not soft
                    else "Baja grupal asegurada en " + area + "."
                )
                + streak_note
            )
        elif ip_diff >= 180:
            headline = f"Abuso de poder (+{ip_diff} IP): {killer_name} pasó la aplanadora"
            quotes = (
                f"{killer_ip} IP contra {victim_ip} IP. El gato detecta bullying patrocinado por el banco.",
                f"{killer_name} trajo artillería pesada para borrar a {victim_name} (+{ip_diff} IP).",
            ) if not soft else (
                f"{killer_name} impuso su ventaja de +{ip_diff} IP frente a {victim_name}.",
            )
            chronicle = (
                f"**{killer_name}** salió con **{killer_ip} IP**{weapon_phrase} a darle una bienvenida educativa a **{victim_name}** ({victim_ip} IP){loss_phrase}. "
                + (
                    "Técnicamente cuenta como kill; moralmente el gato frunce el ceño."
                    if not soft
                    else "Diferencia de equipo decisiva desde el primer intercambio."
                )
                + streak_note
            )
        else:
            headline = f"{killer_name} despachó a {victim_name} en {area}"
            quotes = (
                f"{killer_name} cobró factura completa con {killer_weapon.short_name}.",
                f"Baja limpia registrada: {victim_name} volvió a ciudad sin billete de vuelta.",
                f"El gato asiente con sospecha: {killer_name} hizo su trabajo.",
            )
            chronicle = (
                f"**{killer_name}** ({killer_ip or '?'} IP{weapon_phrase}) firmó el **{killer_share}% del daño** en un {num_parts}v1 "
                f"contra **{victim_name}** ({victim_ip or '?'} IP){loss_phrase}."
                + streak_note
            )
        card_quote = _pick(event_id, quotes)

    # 5. Contextual Tribunal Poll
    if outcome == "betrayal":
        poll_q = f"🤨 Tribunal Botmeh: {killer_name} mató a {victim_name}. ¿Sentencia?"
        poll_opts = (
            "Expulsión inmediata del asado",
            "Fue accidente táctico (guiño)",
            "Se lo merecía hace semanas",
            "Que pague el regear doble",
        )
    elif outcome == "death":
        poll_q = f"🤨 Autopsia Botmeh: ¿Por qué palmó {victim_name}?"
        if num_parts >= 4:
            poll_opts = (
                f"Imposible sobrevivir a {num_parts}v1",
                "Por andar regalado sin scout",
                "Lag de 400ms (excusa clásica)",
                "Quiso donar el set al server",
            )
        else:
            poll_opts = (
                "Skill issue irreversible",
                "Lag / FPS / el gato pisó el router",
                "Counter build injusto",
                "Estaba viendo TikTok en plena pelea",
                "Donación benéfica de silver",
            )
    else:
        poll_q = f"🤨 Veredicto Botmeh sobre la kill de {killer_name} a {victim_name}:"
        if num_parts >= 4 or victim_gatherer or ip_diff >= 180:
            poll_opts = (
                "Kill legítima, el botín no pregunta",
                "Ratada certificada sin honor",
                "Abuso de billetera / números",
                "El gato aprueba el saqueo",
            )
        else:
            poll_opts = (
                "Manos puras · MVP del día",
                "Pura suerte + crítico milagroso",
                "La víctima se desconectó fijo",
                "Normalito · Meh (6/10)",
            )

    should_spoiler = bool(spoiler_humiliation and outcome == "death" and meh_score >= 70)
    return CombatDiagnosis(
        outcome=outcome,
        title=title,
        accent_hex=accent_hex,
        stamp=stamp,
        tags=tuple(tags[:4]),
        meh_score=meh_score,
        meh_label=meh_label,
        headline=headline,
        chronicle=chronicle,
        card_quote=card_quote[:108],
        should_spoiler=should_spoiler,
        poll_question=poll_q[:300],
        poll_options=poll_opts,
    )


def diagnose_battle(
    report: dict,
    players: dict[str, str],
    *,
    roast_level: str = "acido",
    enable_tourist_alert: bool = True,
) -> BattleDiagnosis:
    tracked = {pid: stats for pid, stats in (report.get("participants") or {}).items() if pid in players}
    total_players = int(report.get("total_players") or 0)
    total_kills = int(report.get("total_kills") or 0)
    total_fame = int(report.get("total_fame") or 0)
    guilds = report.get("guilds") or []
    alliances = report.get("alliances") or []
    leaders = report.get("leaders") or {}

    tourists: list[str] = []
    player_badges: dict[str, str] = {}
    mvp_pid = None
    mvp_score = -1

    for pid, stats in tracked.items():
        k = int(stats.get("kills") or 0)
        d = int(stats.get("deaths") or 0)
        a = int(stats.get("assists") or 0)
        dmg = int(stats.get("damage") or 0)
        heal = int(stats.get("healing") or 0)
        role = (stats.get("role") or "").lower()
        impact = k * 5000 + a * 1800 + dmg + int(heal * 1.15) - d * 2500

        if k == 0 and d == 0 and dmg == 0 and heal == 0:
            tourists.append(stats["name"])
            player_badges[pid] = "TURISTA 0/0/0"
        elif heal >= 15_000 and heal >= dmg:
            player_badges[pid] = "SANTO HEALER"
        elif d >= 2 and k == 0 and dmg < 5000:
            player_badges[pid] = "BOLSA DE FAMA"
        elif role == "tank" and a >= 3:
            player_badges[pid] = "MURO DE ACERO"
        elif k >= 3:
            player_badges[pid] = "VERDUGO ZVZ"
        elif dmg >= 20_000:
            player_badges[pid] = "ARTILLERÍA"
        else:
            player_badges[pid] = "EN FILAS"

        if impact > mvp_score and (k > 0 or a > 0 or dmg > 0 or heal > 0):
            mvp_score = impact
            mvp_pid = pid

    squad_mvp = tracked[mvp_pid]["name"] if mvp_pid else None
    if mvp_pid and len(tracked) >= 2 and player_badges.get(mvp_pid) != "TURISTA 0/0/0":
        player_badges[mvp_pid] = "MVP ESCUADRÓN"

    # Determine battle clash shape
    top_clash = ""
    if len(alliances) >= 2:
        a1, a2 = alliances[0], alliances[1]
        top_clash = f"[{a1['name']}] ({a1['players']}) vs [{a2['name']}] ({a2['players']})"
    elif len(guilds) >= 2:
        g1, g2 = guilds[0], guilds[1]
        top_clash = f"{g1['name']} ({g1['players']}) vs {g2['name']} ({g2['players']})"
    elif guilds:
        top_clash = f"{guilds[0]['name']} ({guilds[0]['players']})"

    soft = roast_level == "suave"
    plural_t = len(tourists) > 1
    if enable_tourist_alert and tourists and len(tourists) == len(tracked) and tracked:
        stamp = "PASEO EN CABALLO"
        accent_hex = "#fbbf24"
        headline = f"Auditoría ZvZ #{report['id']}: Escuadrón en modo turismo"
        t_names = ", ".join(tourists)
        verb_fig = "figuraron" if plural_t else "figuró"
        verb_vino = "Vinieron" if plural_t else "Vino"
        verb_firmo = "firmaron" if plural_t else "firmó"
        chronicle = (
            f"Batalla de **{total_players} jugadores** ({top_clash or 'Américas'}) con **{total_kills} bajas** y **{fmt_compact(total_fame)}** de fama. "
            f"Sin embargo, **{t_names}** {verb_fig} en acta con **0 kills, 0 daño y 0 curación**. "
            + (
                f"{verb_vino} a pasear la montura, fichar asistencia del CTA y ver el paisaje desde la retaguardia."
                if not soft
                else "Presencia registrada sin impacto directo en el registro de bajas."
            )
        )
        card_quote = f"Alerta de turismo ZvZ: {t_names} {verb_firmo} planilla con 0/0/0 y cero daño."
    elif enable_tourist_alert and tourists:
        stamp = "ALERTA TURISTA"
        accent_hex = "#60a5fa"
        headline = f"Batalla #{report['id']} · {top_clash or f'{total_players} jugadores'}"
        t_names = ", ".join(tourists[:3])
        verb_lim = "se limitaron" if plural_t else "se limitó"
        verb_vin = "vinieron" if plural_t else "vino"
        chronicle = (
            f"Choque de **{total_players} combatientes** y **{fmt_compact(total_fame)}** de fama PvP. "
            + (f"**{squad_mvp}** cargó la bandera del grupo, " if squad_mvp else "")
            + f"mientras **{t_names}** {verb_lim} a hacer turismo panorámico con 0/0/0."
        )
        card_quote = f"{squad_mvp or 'El grupo'} sudó la camiseta; {t_names} {verb_vin} solo a mirar."
    elif total_players >= 80:
        stamp = "GUERRA TOTAL ZVZ"
        accent_hex = "#38bdf8"
        headline = f"Macro ZvZ #{report['id']} · {top_clash or f'{total_players} jugadores'}"
        chronicle = (
            f"Carnicería a gran escala de **{total_players} jugadores**, **{total_kills} bajas** y **{fmt_compact(total_fame)}** de fama PvP. "
            + (f"Dentro del escuadrón brilló **{squad_mvp}**." if squad_mvp else "El escuadrón sobrevivió para contarlo.")
        )
        card_quote = f"Macro choque de {total_players} jugadores · {total_kills} bajas · {fmt_compact(total_fame)} de fama."
    else:
        stamp = "CHOQUE GRUPAL"
        accent_hex = "#7fb4f7"
        headline = f"Batalla #{report['id']} · {top_clash or f'{total_players} jugadores'}"
        exp_death = leaders.get("most_expensive_death")
        extra = (
            f" La piñata más cara fue **{exp_death['name']}** ({fmt_compact(exp_death['value'])} fama)."
            if exp_death
            else ""
        )
        chronicle = (
            f"Enfrentamiento de **{total_players} jugadores** con **{total_kills} bajas** y **{fmt_compact(total_fame)}** de fama PvP."
            + (f" Referente del escuadrón: **{squad_mvp}**." if squad_mvp else "")
            + extra
        )
        card_quote = (
            f"MVP del escuadrón: {squad_mvp} · {total_kills} bajas totales en {total_players} jugadores."
            if squad_mvp
            else f"{total_players} combatientes, {total_kills} bajas y {fmt_compact(total_fame)} de fama."
        )

    if tourists:
        poll_q = f"🤨 Tribunal ZvZ #{report['id']}: ¿Qué hacían {', '.join(tourists[:2])} con 0 daño y 0 curación?"
        poll_opts = (
            "Paseando el caballo para cobrar CTA",
            "Scouteando el mapa (nadie les cree)",
            "Cuidando el regear desde el portal",
            "Atrapados en el menú de mercado",
        )
    else:
        poll_q = f"🤨 Tribunal ZvZ #{report['id']}: ¿Cómo evaluamos la actuación del escuadrón?"
        poll_opts = (
            f"Carry absoluto de {squad_mvp or 'la party'}",
            "Cumplieron sin despeinarse",
            "Mucho ruido, poco daño",
            "Necesitan urgentemente un caller nuevo",
        )

    return BattleDiagnosis(
        stamp=stamp,
        accent_hex=accent_hex,
        headline=headline,
        chronicle=chronicle,
        card_quote=card_quote[:108],
        tourists=tuple(tourists),
        squad_mvp=squad_mvp,
        player_badges=player_badges,
        poll_question=poll_q[:300],
        poll_options=poll_opts,
    )


def diagnose_profile(
    profile: dict,
    battle_summary: dict | None = None,
    recent_weapons: list[str] | None = None,
    *,
    roast_level: str = "acido",
) -> ProfileDiagnosis:
    name = profile.get("name") or "Jugador"
    kf = int(profile.get("kill_fame") or 0)
    df = int(profile.get("death_fame") or 0)
    ratio = float(profile.get("fame_ratio") or 0)
    pve = int(profile.get("pve_total") or 0)
    pve_b = profile.get("pve_breakdown") or {}
    avalon = int(pve_b.get("Avalon") or 0)
    craft = int(profile.get("crafting_total") or 0)
    gath = int(profile.get("gathering_total") or 0)
    fish = int(profile.get("fishing_fame") or 0)
    farm = int(profile.get("farming_fame") or 0)
    guild = profile.get("guild")

    badges: list[str] = []
    if ratio >= 1.8:
        badges.append("Depredador (Ratio ≥1.8)")
    elif ratio < 0.9 and df > 50_000_000:
        badges.append("Donador Oficial de Silver")
    if avalon >= 500_000_000:
        badges.append("Ciudadano de Avalon")
    if craft >= 300_000_000:
        badges.append("Bezos del Crafting")
    if gath >= 20_000_000:
        badges.append("Esclavo del Pico")
    if fish < 25_000 and pve > 500_000_000:
        badges.append("Alérgico a la Caña")
    if farm >= 5_000_000:
        badges.append("Terrateniente de Islas")
    if not guild:
        badges.append("Ronin Sin Gremio")
    if battle_summary:
        if battle_summary.get("battles", 0) >= 10:
            badges.append(f"Veterano ZvZ ({battle_summary['battles']} batallas)")
        if battle_summary.get("tourist_battles", 0) >= 2:
            badges.append(f"Turista Reincidente (×{battle_summary['tourist_battles']})")

    # Archetype selection
    if ratio >= 1.8 and kf >= 400_000_000:
        archetype = "Tryhard Alfa de Américas"
        accent = "#34d399"
    elif ratio < 0.85 and craft >= 200_000_000:
        archetype = "Magnate Filántropo de PvP"
        accent = "#fbbf24"
    elif craft >= 450_000_000:
        archetype = "Oligarca del Crafting"
        accent = "#f59e0b"
    elif not guild:
        archetype = "Mercenario Errante"
        accent = "#c084fc"
    elif battle_summary and battle_summary.get("battles", 0) >= 12:
        archetype = "Adicto a los CTA"
        accent = "#38bdf8"
    elif ratio >= 1.5:
        archetype = "Verdugo de Confianza"
        accent = "#34d399"
    elif ratio < 0.9:
        archetype = "Piñata Certificada"
        accent = "#fb7185"
    else:
        archetype = "Soldado del Equilibrio"
        accent = "#60a5fa"

    # Satirical roast paragraph
    soft = roast_level == "suave"
    parts = []
    if ratio < 0.9:
        parts.append(
            f"Con un ratio de **{ratio:.2f}** ({fmt_compact(kf)} kill fame vs {fmt_compact(df)} death fame), "
            f"**{name}** es el patrocinador oficial de los enemigos en Albion Américas."
            if not soft
            else f"**{name}** registra un ratio PvP de **{ratio:.2f}** ({fmt_compact(kf)} / {fmt_compact(df)})."
        )
    elif ratio >= 1.7:
        parts.append(
            f"**{name}** presume ratio de **{ratio:.2f}** y **{fmt_compact(kf)}** de kill fame; "
            f"el gato sospecha que sí tiene monitor encendido al jugar."
            if not soft
            else f"**{name}** destaca con ratio sólido de **{ratio:.2f}** y **{fmt_compact(kf)}** de fama PvP."
        )
    else:
        parts.append(
            f"**{name}** camina sobre la cuerda floja con ratio **{ratio:.2f}** ({fmt_compact(kf)} kills / {fmt_compact(df)} muertes)."
        )

    if avalon >= 500_000_000:
        pct = round((avalon / max(1, pve)) * 100)
        parts.append(f"El **{pct}%** de sus **{fmt_compact(pve)}** de PvE viene de Avalon; ya paga alquiler en los Caminos.")
    elif craft >= 300_000_000:
        parts.append(f"Sus **{fmt_compact(craft)}** de Crafting explican de dónde sale el silver para seguir financiando sets.")
    elif gath >= 20_000_000:
        parts.append(f"Con **{fmt_compact(gath)}** de Gathering, conoce cada nodo del continente mejor que su casa.")
    elif fish < 20_000 and farm < 100_000:
        parts.append("Casi cero pesca y granja: si no explota ni da fama PvP, no lo toca ni con un palo.")

    if battle_summary and battle_summary.get("battles", 0) > 0:
        tb = battle_summary.get("tourist_battles", 0)
        role_txt = battle_summary.get("top_role") or "versátil"
        parts.append(
            f"En los últimos 30 días suma **{battle_summary['battles']} ZvZ** (rol principal: **{role_txt}**)"
            + (f", incluyendo **{tb}** en modo turista 0/0/0." if tb else ".")
        )
    elif recent_weapons:
        top_spec = parse_item_type(recent_weapons[0])
        _, role_es = classify_weapon_role(recent_weapons[0])
        parts.append(f"Arma insignia reciente: **{top_spec.short_name}** ({role_es}).")

    quote = (
        f"{archetype} · Ratio {ratio:.2f} · "
        + (f"{fmt_compact(craft)} crafting" if craft >= 300_000_000 else f"{fmt_compact(kf)} Kill Fame")
        + (f" · {badges[0]}" if badges else "")
    )

    return ProfileDiagnosis(
        archetype=archetype,
        accent_hex=accent,
        badges=tuple(badges[:5]) or ("Sin antecedentes penales",),
        roast=" ".join(parts),
        card_quote=quote[:104],
    )


def diagnose_duel(
    left_profile: dict,
    right_profile: dict,
    left_zvz: dict | None = None,
    right_zvz: dict | None = None,
) -> DuelDiagnosis:
    metrics = [
        (left_profile["kill_fame"], right_profile["kill_fame"]),
        (left_profile["fame_ratio"], right_profile["fame_ratio"]),
        (left_profile["pve_total"], right_profile["pve_total"]),
        (left_profile["crafting_total"] + left_profile["gathering_total"], right_profile["crafting_total"] + right_profile["gathering_total"]),
    ]
    if left_zvz and right_zvz:
        metrics.append((left_zvz.get("battles", 0), right_zvz.get("battles", 0)))
        metrics.append(
            (
                left_zvz.get("damage", 0) + left_zvz.get("healing", 0),
                right_zvz.get("damage", 0) + right_zvz.get("healing", 0),
            )
        )
    s_left = sum(1 for a, b in metrics if a > b)
    s_right = sum(1 for a, b in metrics if b > a)

    ln = left_profile["name"]
    rn = right_profile["name"]
    if s_left > s_right:
        winner = ln
        verdict = (
            f"**{ln}** se lleva el fallo del gato por **{s_left}–{s_right}** frente a **{rn}**. "
            f"Los números no mienten: aquí ya sabemos quién carrea y quién lleva las pociones."
        )
        quote = f"Veredicto del Tribunal: {ln} domina el duelo ({s_left}-{s_right}) sobre {rn}."
    elif s_right > s_left:
        winner = rn
        verdict = (
            f"**{rn}** se impone por **{s_right}–{s_left}** sobre **{ln}**. "
            f"El gato recomienda a {ln} revisar la build antes de volver a pedir comparación."
        )
        quote = f"Veredicto del Tribunal: {rn} domina el duelo ({s_right}-{s_left}) sobre {ln}."
    else:
        winner = None
        verdict = (
            f"Empate técnico **{s_left}–{s_right}** entre **{ln}** y **{rn}**. "
            f"Se ordena duelo 1v1 en Zona Negra sin amigos para desempatar."
        )
        quote = f"Empate técnico ({s_left}-{s_right}): el gato exige 1v1 sin zerg para desempatar."

    return DuelDiagnosis(
        winner_name=winner,
        score_left=s_left,
        score_right=s_right,
        verdict=verdict,
        card_quote=quote[:106],
    )


def compute_squad_awards(profiles: list[dict], zvz_rows: list[dict]) -> list[tuple[str, str, str]]:
    awards: list[tuple[str, str, str]] = []
    if profiles:
        top_ratio = max(profiles, key=lambda p: (p["fame_ratio"], p["kill_fame"]))
        awards.append(("👑 El Carry Supremo", top_ratio["name"], f"Ratio {top_ratio['fame_ratio']:.2f} · {fmt_compact(top_ratio['kill_fame'])} KF"))

        top_donor = max(profiles, key=lambda p: (p["death_fame"], -p["fame_ratio"]))
        awards.append(("💸 Donador Oficial", top_donor["name"], f"{fmt_compact(top_donor['death_fame'])} Death Fame · Ratio {top_donor['fame_ratio']:.2f}"))

        top_pve = max(profiles, key=lambda p: p["pve_total"])
        awards.append(("🐉 Adicto al PvE", top_pve["name"], f"{fmt_compact(top_pve['pve_total'])} PvE Total"))

        top_econ = max(profiles, key=lambda p: p["crafting_total"] + p["gathering_total"])
        awards.append(("🏭 Magnate del Mercado", top_econ["name"], f"{fmt_compact(top_econ['crafting_total'])} Craft · {fmt_compact(top_econ['gathering_total'])} Gath"))

    if zvz_rows:
        active = [r for r in zvz_rows if r["battles"] > 0]
        if active:
            top_zvz = max(active, key=lambda r: (r["battles"], r["kills"] + r["assists"]))
            awards.append(("⚔️ Soldado del CTA", top_zvz["name"], f"{top_zvz['battles']} ZvZ · {top_zvz['kills']}K/{top_zvz['deaths']}D/{top_zvz['assists']}A"))

            top_support = max(active, key=lambda r: (r["healing"], r["assists"]))
            if top_support["healing"] > 0:
                awards.append(("🩺 Santo Soporte", top_support["name"], f"{fmt_compact(top_support['healing'])} curación · {top_support['assists']} asist."))

            tourists = [r for r in active if r["tourist_battles"] > 0]
            if tourists:
                top_tourist = max(tourists, key=lambda r: (r["tourist_battles"], -r["damage"]))
                awards.append(("🧳 Turista Estrella", top_tourist["name"], f"{top_tourist['tourist_battles']} ZvZ con 0/0/0 y 0 daño"))
    return awards

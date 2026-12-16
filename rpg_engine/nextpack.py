"""Пакет следующего хода: одно маленькое чтение вместо пяти больших.

Ведущий в длинном чате уже держит в контексте правила, сцену и сказанное.
Перед каждым ходом ему нужно только то, что код посчитал после его записи:
замечания свёртки, вердикт прозы, sha ``TURN.json``, кости, чужие сроки, волю
присутствующих и границы редкого знания. Раньше за этим перечитывались
``GM_BRIEF`` (42 КБ), ``HOT`` (65 КБ, ради ``lint``), ``CHECKS`` и страницы
присутствующих NPC (25–55 КБ каждый ход) — каждое чтение раздувало чат и
задерживало сцену. ``recovery/NEXT.json`` держится в нескольких килобайтах.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import authorial, cognition, directives, dread, inquiry, lore, medical, will, fusion, narrative

PATH = "recovery/NEXT.json"
from .limits import NEXT_HARD as HARD_BYTES, NEXT_TARGET as TARGET_BYTES  # noqa: E402
DUE_HOURS = 6
FIELD = 170
RULE = ("Сводка не заменяет источник. memory/ — при первом появлении NPC/вопросе о прошлом; "
        "прочитанное не перечитывай. При отставании — локальные подтверждённые TURN. "
        "Закрытие сессии: recovery/SESSION_CLOSE.json {\"close\": true}, отчёт SESSION_CLOSE_REPORT.md. "
        "echo — доступное Шики событие из прошлого. Известный ID — архив; иначе recovery/RECALL.json {\"q\": [\"вопрос\"]}, ответ NEXT.recall.")
SOURCE_PRIORITY = ("Прямая поправка > первоисточник с поздними изменениями > канон > карточка > HOT/NEXT/GM_BRIEF. "
                   "state_snapshot — снимок, current_facts — источниковые переходы. Для одежды, вещей, статуса, ран, знаний проверь последний меняющий ход; " 
                   "не возвращай утраченные признаки из исходного канона. Пустая сводка не отменяет факт.")


def _short(text, limit=FIELD):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _parse(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _clock(value):
    at = _parse(value)
    return at.strftime("%d.%m %H:%M") if at else str(value or "")


def next_id(hot):
    cursor = hot.get("cursor") or {}
    handoff = hot.get("handoff") or {}
    # The cold session is already closed while the last accepted narrative
    # cursor still belongs to the preceding session. Do not advertise
    # s08.text.107 at a verified S08 -> S09 handoff.
    # Сессия может кончаться внеигровым ходом (s11.text.079 после сыгранного 077): закрыта та же сессия — новый номер.
    closed_here = str(handoff.get("closed")) == str(hot.get("session")) and handoff.get("closed") is not None
    if (handoff.get("last_turn") == cursor.get("id") or closed_here) and handoff.get("first_turn"):
        return handoff["first_turn"]
    try:
        return f"s{int(hot.get('session', 0)):02d}.text.{int(cursor.get('seq', 0)) + 1:03d}"
    except (TypeError, ValueError):
        return None


def _will_line(hot, key):
    profile = (hot.get("_psyche") or {}).get(key) or {}
    plans = [a for a in (profile.get("intent") or {}).values()
             if isinstance(a, dict) and a.get("status", "committed") in ("committed", "active")]
    lines = []
    for plan in plans[:2]:
        bits = [_short(plan.get("goal"), 120)]
        if plan.get("next"):
            bits.append("шаг: " + _short(plan["next"]) + (f" (к {_clock(plan['due'])})" if plan.get("due") else ""))
        if plan.get("flaw"):
            bits.append("слабость: " + _short(plan["flaw"], 120))
        if plan.get("against_shiki"):
            bits.append("против Шики: " + _short(plan["against_shiki"], 120))
        lines.append("; ".join(b for b in bits if b))
    decides = (profile.get("psyche") or {}).get("decides")
    if decides:
        lines.append("решает: " + _short(decides, 120))
    return lines


def _due(hot, brief, always_present=()):
    now = _parse((hot.get("cursor") or {}).get("at"))
    horizon = now + timedelta(hours=DUE_HOURS) if now else None
    out = []
    for clock in ((brief.get("world") or {}).get("clocks") or []):
        due = _parse(clock.get("due"))
        if due and horizon and due <= horizon:
            out.append((due, f"{_clock(clock['due'])} {clock.get('owner') or ''}: {_short(clock.get('what'))}"
                             f" → если никто не помешает: {_short(clock.get('if_unopposed'), 140)}"))
    for item in will.soon(hot, hours=DUE_HOURS, always_present=always_present):
        due = _parse(item.get("due"))
        decide = (due + timedelta(hours=will.GRACE_HOURS)).strftime("%H:%M") if due else "?"
        out.append((due or datetime.max, f"{_clock(item.get('due'))} {item['name']}: {_short(item.get('next'))}"
                                         f" → {_short(item.get('if_unopposed'), 140)} (не решишь до {decide} — "
                                         "решит бросок)"))
    out.sort(key=lambda x: x[0])
    return [text for _, text in out][:8]


# Только формат и неизменные границы, без сценарного шаблона.
FORM = ("Дата · время, место; Книжная прямая речь, ясные говорящие, авторские ремарки при репликах курсивом, абзацы. "
        "Цельная авторская сцена, присутствие Шики: заявка — намерение; мысли, эмоции, телесность и быт Шики свободны, новые реплики и решения — игроку; причинное прерывание допустимо (PLAYER_GATE semantic-v1). "
        "Реакция зависит от свидетеля, его истории и знания (present.<id>.knows). Выдержи линию разговора, обеспечь естественное завершение эпизода. "
        "NPC живут самостоятельно; доступное Шики событие покажи. Немера — ref/NEMERA.md, действует сама. "
        "Числа механики только в записи. Последняя строка — **Ход Шики.**")



RECENT_TURNS = 40   # план просят у тех, кто был в игре не дальше стольких ходов назад


def must(hot, always_present=(), entries=None, *, unlimited=False, followups=True):
    """Обязательное на этот ход: короткий список вместо десятка советов.

    Замечания ведущий пропускал по 12 ходов подряд (s08.053–062); здесь не больше
    трёх пунктов, каждый — одно конкретное действие в этой сцене или записи.
    """
    out = inquiry.must(hot)
    for entry, names, turn in (lore.first_sight(hot, entries or []) if unlimited else lore.first_sight(hot, entries or [])[:1]):
        if authorial.active_cursor(hot):
            out.append(f"След увиденного: {', '.join(names[:5])} впервые столкнулись с «{entry.get('title') or entry['id']}» "
                       f"({turn}). Учитывай событие в их знании и действиях; dread фиксируй при реальном изменении или осмысленной реакции.")
            continue
        out.append(f"След увиденного: {', '.join(names[:5])} впервые столкнулись с «{entry.get('title') or entry['id']}» "
                   f"({turn}). Это не проходит за ход: {entry.get('first_sight') or 'вопросы, отрицание, страх, слух'} "
                   "— в этой сцене и за кадром; запиши в их dread.")
    present = (hot.get("scene") or {}).get("present") or []
    pending = dread.pending(hot, present, always_present)
    for key, row in (pending if unlimited else pending[:2]):
        name = will._name(hot, key)
        known = ((hot.get("_psyche") or {}).get(key) or {}).get("dread")
        if row.get("need") and known:
            out.append(f"Реакция на Шики: {name} рядом с {row.get('since')}, в этой встрече реакции нет. "
                       f"Прежде — {dread.summary(hot, key)}. Что изменилось после увиденного сегодня и что "
                       f"из этого сделано здесь: сдвиг, hold или down — d.cast.{key}.dread.")
        elif row.get("need"):
            out.append(f"Реакция на Шики: {name} рядом с {row.get('since')}, отношение к Шики не сыграно. "
                       "Что видит и знает о Шики, как объясняет это по своему опыту и что из этого делает "
                       "здесь — решение, оговорка, проверка, расчёт; равнодушие тоже выбор. Запиши "
                       f"d.cast.{key}.dread: saw, reads, does, stage ({dread.summary(hot, key)}).")
        else:
            out.append(f"{name} {row.get('quiet')} хода рядом с Шики без новой реакции: увидел новое — сдвиг "
                       f"в поступке и d.cast.{key}.dread; нет — dread.hold с тем, что подтвердилось.")
    due = will.due_here(hot, always_present)
    for key, name, plan in (due if unlimited else due[:1]):
        out.append(f"{will._name(hot, key)} рядом, а срок плана «{_short(plan.get('next') or plan.get('goal'), 120)}» "
                   f"прошёл — сыграй этот ход в сцене: сделано, сорвалось по слабости или смена тактики; "
                   f"запиши d.cast.{key}.intent.{name}: status и outcome.")
    if not followups:
        return out if unlimited else out[:3]
    # Новый план — только тем, кто значим для Шики (встречал его, имеет характер или шёл против него)
    # и был в игре недавно: давно ушедшему пациенту план не нужен.
    from .aging import _ordinal
    now = _ordinal((hot.get("cursor") or {}).get("id")) or 0
    touched = (will._state(hot).get("touched") or {})
    significant = [(k, l) for k, l in will.without_plan(hot)
                   if (l.get("against_shiki") or any(((hot.get("_psyche") or {}).get(k) or {}).get(f)
                                                     for f in ("dread", "psyche")))
                   and now - (_ordinal(touched.get(k)) or 0) <= RECENT_TURNS]
    for key, last in (significant if unlimited else significant[:1]):
        plan = last.get("goal") or last.get("outcome") or last.get("next") or last.get("key")
        out.append(f"У {will._name(hot, key)} закрыт план «{_short(plan, 80)}» "
                   f"({last.get('status')}), нового нет: впиши d.cast.{key}.intent.<ключ> — goal, next, due, "
                   "flaw, if_unopposed. Исход — видимая перемена мира, что может дойти до Шики (приезд, сделка, "
                   "исчезновение, слух, смерть), не «получит перечень, но не…».")
    return out if unlimited else out[:3]


def _portrayal(card):
    """Only public card cues, with provenance when the card records it."""
    since = card.get("since") or {}
    return {
        key: {"value": _short(card[key], limit), **({"source": since[key]} if since.get(key) else {})}
        for key, limit in (("voice", 260), ("wants", 210))
        if isinstance(card.get(key), str) and card[key].strip()
    }


def build(hot, brief, checks, entries, always_present=(), rules=None, happened=None, echoed=None, near=None,
          recall=None, news=None, extra=None):
    cursor = brief.get("cursor") or {}
    present = [k for k in (hot.get("scene") or {}).get("present") or [] if k != lore.SHIKI]
    pack = {
        "schema": "npr-next/1",
        "cursor": cursor.get("id"),
        "next_id": next_id(hot),
        "header": " ".join(x for x in (cursor.get("date"), cursor.get("time")) if x),
        "place": cursor.get("place"),
        "turn_file": (brief.get("turn_file") or {}).get("sha"),
        # 24.11.2026: ведущий ждал свёртку («ход сыгран, но пока не записан») — свёртка идёт около минуты,
        # а игрок отвечает быстрее; ходы из истории git код сворачивает по порядку сам.
        "write": ("Запись не ждёт свёртку. SHA последней записи, turn_file при свежем старте. "
                  "cursor/lag.recorded_turn отстали — подтверждённые TURN по порядку; не повторяй dice/chakra/must. "
                  "Неизвестное не факт. SHA конфликт: прочти TURN; совпал — сохранён, иначе не перезаписывай."),
        "lag": {"at": cursor.get("at"), "recorded_turn": (brief.get("turn_file") or {}).get("turn"),
                "dice_for": next_id(hot), "chakra_at": ((hot.get("shiki") or {}).get("chakra") or {}).get("at")},
        "fold_errors": checks.get("fold_errors") or [],
    }
    act = hot.get("act") or {}
    if act and pack["next_id"]:
        session = int(pack["next_id"].split(".", 1)[0][1:])
        if session >= act["first_session"]:
            within_act = session - act["first_session"] + 1
            pack["session_label"] = f"Акт {act['number']}, сессия {within_act}"
    if rules:
        pack["directives"] = dict(rules, rule="standing — выше GM_CORE/навыка до отмены; standing_ids по порядку. recent — уточнение, не постоянное правило.")
    if (extra or {}).get("ages"):   # возраст на дату хода от дня рождения (canon.ages_now)
        pack["ages"] = dict(extra["ages"], rule="Возраст на дату хода от дня рождения: не менять и не брать "
                                                "из оригинала Naruto; растёт сам с календарём.")
    from . import news as world_news, obligations
    if world_news.modern(hot):
        candidates = [(kind, (extra or {}).get(kind), None)
                      for kind in ("resync", "arc_must", "body")]
        candidates = [("arc" if kind == "arc_must" else kind, text, ident) for kind, text, ident in candidates]
        candidates.extend(("due" if "срок плана" in text else "scene", text, None)
                          for text in must(hot, always_present, entries, unlimited=True, followups=False))
        duty, ids, queued = obligations.select(hot, candidates)
        if duty:
            pack["must"], pack["must_ids"] = duty, ids
        if queued:
            pack["must_pending"] = {"items": queued, "source": "GM_ONLY.json#will.obligations",
                                    "rule": "Очередь, не выполнено; будет пересмотрена по актуальному состоянию."}
        if news and news.get("id") and news.get("must"):
            pack["news_id"] = news["id"]
            pack["news_offer"] = news["must"]
        # Text and turn-count heuristics can suggest a revision. They cannot
        # establish an in-world motive, a new incident or a deadline.
        advisory_keys = ("favor", "drama") if authorial.active_cursor(hot) else ("favor", "drama", "unease")
        advisory = next((extra[k] for k in advisory_keys if (extra or {}).get(k)), None)
        if not advisory and news and not news.get("id"):
            advisory = news.get("must")
        if advisory:
            pack["scene_review"] = {
                "cue": _short(advisory, 410),
                "rule": "Оцени по обстоятельствам сцены. Исход определяют причины мира и поступки персонажей.",
            }
    else:
        duty = must(hot, always_present, entries)
        if (extra or {}).get("drama"):   # глава, почин, разговор NPC, ритм — один пункт (drama.must)
            duty = [extra["drama"]] + duty[:2]
        if not authorial.active_cursor(hot) and (extra or {}).get("unease"):  # тревога рядом с Шики пропала (favor.unease_must)
            duty = [extra["unease"]] + duty[:2]
        if (extra or {}).get("favor"):   # мир не подыгрывает: окно похвал и уступок перекошено (favor.must)
            duty = [extra["favor"]] + duty[:2]
        if news and news.get("must"):   # мир доходит до Шики: весть или чужой шаг в затянувшейся сцене
            duty = [news["must"]] + duty[:2]
        if (extra or {}).get("body"):    # тело после раны: исход кости состояния (body.py)
            duty = [extra["body"]] + duty[:2]
        if (extra or {}).get("arc_must"):   # канон арки просрочен рядом с Шики (arcs.must)
            duty = [extra["arc_must"]] + duty[:2]
        if (extra or {}).get("resync"):     # перечитать стартовый пакет в нынешнем чате (hot.resync_item)
            duty = [extra["resync"]] + duty[:2]
        if duty:
            from .overlay import obligation_ids
            pack["must"] = duty
            pack["must_ids"] = obligation_ids(pack["cursor"], duty)
    if happened is None:
        happened = will.offscreen(hot)
    if happened:
        pack["offscreen"] = {"rule": "Случилось без Шики, он этого не знает. Это факт мира: последствия "
                                     "встречаются там, куда дойдёт канал — слух, документ, человек, перемена; "
                                     "исход, требующий встречи с Шики, случается в ближайшей возможной сцене.",
                             "events": happened}
    pack["form"] = FORM if not authorial.active_cursor(hot) else FORM.replace("Последняя строка", authorial.rule_for(pack.get("next_id")) + " Последняя строка")
    if authorial._pair(cursor.get("id")) >= (40, 66):
        pack["form"] = pack["form"].replace("Последняя строка", "Шики: игрок задаёт вектор, автор раскрывает эмоции, мимику, интонации и память без новых существенных решений. Многоголосая сцена: фактический состав и ясная атрибуция; оба навыка при письме и редактуре. Последняя строка")
    for key in ("arc", "canon_review", "canon", "style"):   # события арки, канон к сцене, образец манеры
        if (extra or {}).get(key) and (key != "style" or not authorial.active_cursor(hot)):
            pack[key] = extra[key]
    if echoed:
        pack["echo"] = echoed
    if recall:
        pack["recall"] = recall
    if near:
        pack["limits"] = near
    # Замечания к прошлым ходам ведущий уже видел: в пакет — к последнему ходу и о текущем состоянии.
    state_kinds = ("plot", "fight", "memory", "will", "echo")
    pack["checks"] = [f"[{c.get('kind')}] {c.get('text')}" for c in checks.get("checks") or []
                      if c.get("turn") in (None, cursor.get("id")) or c.get("kind") in state_kinds and
                      c.get("turn") == cursor.get("id")]
    source_conflicts = [c for c in checks.get("checks") or []
                        if c.get("turn") in (None, cursor.get("id"))
                        and c.get("kind") in ("contradiction", "historical", "source", "entity_claim")]
    if source_conflicts:
        pack["source_review"] = {
            "required": True,
            "rule": ("Перед следующим фактическим выводом найди исходный и последний меняющий архивный "
                     "ход. HOT не определяет победителя конфликта; пустота сводки не значит неизвестность."),
            "items": [_short(c.get("text"), 220) for c in source_conflicts[:2]],
        }
    # Художественный линтер остаётся диагностикой хранителя, не подсказкой писателю.
    people = {}
    cognitive = cognition.enabled(pack["next_id"])
    if cognitive:
        pack["cognition"] = cognition.newcomer_packet(pack["next_id"])
    for key in present:
        if key in always_present:
            continue
        entry = {"name": lore._name(hot, key), "reaction": dread.summary(hot, key)}
        if cognitive:
            entry["cognition"] = cognition.view(hot, key, pack["next_id"])
        knows = ((extra or {}).get("knows") or {}).get(key)
        if knows:   # знакомство до сессии и сведения о Шики (acquaint.view): чего NPC не знает — не говорит
            entry["knows"] = knows
        who = ((extra or {}).get("knows") or {}).get(f"{key}#who")
        if who:     # исходный канон; не актуальная одежда/принадлежность
            entry["who"] = who
        card = (hot.get("cast") or {}).get(key) or {}
        portrayal = _portrayal(card)
        if portrayal:
            entry["portrayal"] = portrayal
        since = card.get("since") or {}
        state = {}
        for field in ("state", "body", "stance", "look", "facts"):
            if card.get(field) is not None:
                state[field] = {"value": _short(card[field], 480),
                                "source": since.get(field),
                                "ref": f"recovery/HOT.json#cast.{key}.{field}",
                                "rule": "снимок; сверить последнее изменяющее событие"}
        if state:
            entry["state_snapshot"] = state
        current = ((extra or {}).get("current_facts") or {}).get(key)
        if current:
            entry["current_facts"] = current
        gap = ((extra or {}).get("gap") or {}).get(key)
        if gap:     # давний знакомый вернулся после разлуки (drama.gaps): прожитое время видно
            entry["gap"] = gap
        past = ((extra or {}).get("past") or {}).get(key)
        if past:    # прошлые сессии с Шики по теме сцены (echo.present_past): его память — отсюда и из knows
            entry["past"] = past
        lines = _will_line(hot, key)
        if lines:
            entry["will"] = lines
        people[key] = entry
    if people:
        pack["present"] = people
    fences = lore.fences(hot, entries, present)
    if fences:
        pack["fences"] = fences
    due = _due(hot, brief, always_present)
    if due:
        pack["due"] = due
    fight = brief.get("fight") or {}
    if fight.get("dice"):
        pack["dice"] = fight["dice"]
    if fight.get("chakra"):
        pack["chakra"] = fight["chakra"]
    if fusion.active(hot):
        # A standing NPC instruction was valid only before the irreversible fusion.
        pack["form"] = pack["form"].replace("Немера — ref/NEMERA.md, действует сама.", "Немера объединена с Шики; ref/FUSION.md.")
        if pack.get("directives"):
            pack["directives"]["rule"] += " После s14.text.045 указания об отдельной Немере исторические; иные директивы действуют."
        pack["fusion_profile"] = {"id": fusion.PROFILE, "source": fusion.SOURCE, "ref": "campaigns/shiki/ref/FUSION.md", "nemera_independent": False, "pact": "terminated"}
    nemera = None if fusion.active(hot) else ((hot.get("shiki") or {}).get("nemera_chakra"))
    if isinstance(nemera, dict) and nemera.get("value") is not None:   # её запас отдельно от сотни Шики
        pack.setdefault("chakra", {})["nemera"] = {k: nemera[k] for k in ("value", "max", "range_meters") if k in nemera}
    if fight.get("active"):
        pack["fight"] = {k: v for k, v in fight.items() if k not in ("dice", "rules", "ref")}
        if fight["active"].get("reaction_window"):
            pack["reaction_window"] = fight["active"]["reaction_window"]
        # Подсказка не потеряется в длинном чате: ключевые постоянные способности
        # должны проявляться в описании боя до выбора действий Шики.
        pack["battle_passives"] = fusion.passives(hot) if fusion.active(hot) else (
            "Шики ВСЕГДА в змеином Режиме отшельника Рьючидо: природная "
            "сенсорика вокруг (в т.ч. вне зрения), усиленные скорость, сила, "
            "реакция, стойкость; 'Пустой клык' защищает от обычных ядов. "
            "Договор стадии 6: цельная холодная кожа, прямой риск контакта "
            "кожа-к-коже или кровь-в-рану/слизистую (не воздух, не предметы); "
            "видимая чакра Шики всегда чёрная, без автоматической токсичности. "
            "В каждом боевом ходе литературно покажи уместные сведения и эффекты "
            "этих пассивов ДО заявки Шики. Вечный Мангекё действует лишь после явной "
            "активации игроком; если глаза сейчас включены, добавь базовое зрение Шарингана "
            "и уникальные глазные техники по листу. "
            "Максимальная скорость освоенных печатей — не long; "
            "меч Суми проводит ЛЮБОЙ освоенный тип чакры без бесплатных эффектов. "
            "Не включай глаза и не выбирай заряд меча за игрока. "
            "Источник: SHIKI.md, ref/TECHNIQUES.md, ref/COMBAT.md."
        )
    if (extra or {}).get("capabilities"):
        pack["capabilities"] = dict(extra["capabilities"])
        # The full technique catalogue is static, not current scene state.
        # Keep the core, routes and unavailable IDs inline; in a fight retain
        # the catalogue as a quick reference. The exact registry is addressable.
        if not fight.get("active") and pack["capabilities"].get("registry"):
            catalogue = pack["capabilities"].pop("catalog", [])
            if catalogue:
                pack["capabilities"]["catalog_ref"] = pack["capabilities"]["registry"]
                pack["capabilities"]["catalog_ids"] = [row["id"] for row in catalogue]
                pack["capabilities"]["catalog_count"] = len(catalogue)
                pack["capabilities"]["unavailable_ids"] = [
                    row["id"] for row in catalogue if row.get("activation") == "unavailable"]
                pack["capabilities"]["catalog_rule"] = (
                    "Полный арсенал по catalog_ref и ref/TECHNIQUES.md; "
                    "отсутствие в кратком пакете не означает отсутствие навыка.")
        kit = (hot.get("things") or {}).get("shiki_medical_kit")
        pack["medical"] = medical.context(hot, compact=True)
        pack["state_sources"] = {
            "injuries": "recovery/HOT.json#injuries",
            "body": "recovery/HOT.json#body",
            "things": "recovery/HOT.json#things",
            "research": "recovery/HOT.json#shiki",
            "medical_kit": {key: kit[key] for key in ("holder", "state", "turn") if key in kit}
                           if isinstance(kit, dict) else {"status": "unknown"},
        }
    scene = hot.get("scene") or {}
    if scene or (extra or {}).get("capabilities"):
        pack["scene_context"] = {"as_of": scene.get("as_of"), "source": "recovery/HOT.json#scene",
                                 **{key: scene[key] for key in ("situation", "positions", "pressure")
                                    if scene.get(key)}}
    if (extra or {}).get("capabilities"):
        from .preflight import RULE as preflight_rule, ADAPTIVE_RULE
        pack["preflight"] = ADAPTIVE_RULE if authorial.active_cursor(hot) else preflight_rule
    attach_narrative(pack, (extra or {}).get("narrative"))
    next_turn = authorial._pair(pack.get("next_id"))
    if next_turn >= authorial.NOVEL_START and isinstance(pack.get("preflight"), str):
        pack["preflight"] = pack["preflight"].replace(authorial.RULE, authorial.rule_for(pack.get("next_id")))
    if next_turn >= authorial.FREE_PROSE_START:
        from .preflight import LIVE_RULE, LIVE_NARRATIVE_RULE
        writing = (authorial.EMBODIED_FORM if next_turn >= authorial.EMBODIED_START else
                   "Подхвати живое действие и состояние Шики из scene_context. Разыграй, как "
                   "чужие слова, движения и дела меняют происходящее. ")
        pack["form"] = writing + (
            "Оба навыка. Выбери отрывок до письма и по нему отредактируй всю сцену до записи. "
            "Книжный диалог. Говорящий ясен с первой неочевидной реплики. Значимые ремарки, включая "
            "ремарки Шики, вплетай в реплики курсивом: просодия, пауза, мимика и движение по ситуации. "
            "В бою — референс 6 и видимое окно до попадания. Дата · день недели · время, место. "
            "Числа механики только в записи. Последняя строка — **Ход Шики.**")
        if "preflight" in pack:
            pack["preflight"] = LIVE_NARRATIVE_RULE if pack.get("narrative") else LIVE_RULE
    pack["source_priority"] = SOURCE_PRIORITY
    pack["rule"] = RULE
    _fit(pack)
    # Optional retrieval must not displace rules, dice, clocks, or NPC cues.
    facts = (extra or {}).get("scene_facts") or {}
    if facts.get("items") and _size(pack) < TARGET_BYTES:
        ceiling = min(TARGET_BYTES, _size(pack) + 4096)
        compact = dict(facts, items=list(facts["items"]))
        pack["scene_facts"] = compact
        while compact["items"] and _size(pack) > ceiling:
            compact["items"].pop()
            compact["omitted"] = compact.get("omitted", 0) + 1
        if not compact["items"]:
            pack.pop("scene_facts", None)
    return pack


def _body(pack):
    # One line per top-level block: readable in GitHub, no indentation tax
    # inside large nested lists. Use exactly the same byte budget as on disk.
    return "{\n" + ",\n".join(json.dumps(k, ensure_ascii=False) + ": " +
                               json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                               for k, v in pack.items()) + "\n}\n"


def _size(pack):
    return len(_body(pack).encode("utf-8"))


def _cut(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _squeeze_fight(pack):
    fight = pack.get("fight") or {}
    fight.pop("last_fight", None)
    injuries = {}
    for who, wounds in (fight.get("injuries") or {}).items():
        serious = [f"{w.get('where')}: {w.get('severity')}" for w in wounds
                   if w.get("severity") in ("средняя", "тяжёлая", "критическая")]
        light = len(wounds) - len(serious)
        if serious or light:
            injuries[who] = serious + ([f"лёгких: {light}"] if light else [])
    if injuries:
        fight["injuries"] = injuries
    active = fight.get("active") or {}
    if active:
        active["recent_rolls"] = [{k: (_cut(v, 80) if k == "what" else v) for k, v in r.items()}
                                  for r in (active.get("recent_rolls") or [])[-2:]]


def _squeeze_arc(pack):
    arc = pack.get("arc") or {}
    if arc.get("next"):
        arc["next"] = [_cut(x, 260) for x in arc["next"][:2]]
    if arc.get("happened"):
        arc["happened"] = [_cut(x, 200) for x in arc["happened"][:2]]


PRESENT_KEEP = {"knows": 420, "who": 360}   # знание и характер — суть жалоб игрока, режутся последними


def _squeeze_present(pack):
    for person in (pack.get("present") or {}).values():
        # A redundant mutable snapshot can be shortened, but never discard
        # source-backed negative facts or their exact source references.
        for item in (person.get("state_snapshot") or {}).values():
            item["value"] = _cut(item.get("value", ""), 160)
        for item in (person.get("portrayal") or {}).values():
            item["value"] = _cut(item["value"], 160)
        for key, value in list(person.items()):
            if key != "name" and isinstance(value, str):
                person[key] = _cut(value, PRESENT_KEEP.get(key, 160))
            elif isinstance(value, list):
                person[key] = [_cut(v, 140) if isinstance(v, str) else v for v in value[:2]]


def _squeeze_minor(pack):
    pack.pop("echo", None)
    pack.pop("scene_review", None)
    if pack.get("fences"):
        pack["fences"] = [_cut(f, 300) if isinstance(f, str) else f for f in pack["fences"][:2]]
    if pack.get("due"):
        pack["due"] = pack["due"][:2]


def _squeeze_checks(pack):
    if pack.get("checks"):
        pack["checks"] = [_cut(c, 220) for c in pack["checks"][-3:]]


def _squeeze_cognition(pack):
    for person in (pack.get("present") or {}).values():
        state = person.get("cognition") or {}
        if state.get("topics"):
            state["topics"] = dict(list(state["topics"].items())[:1])


_SQUEEZE = (_squeeze_cognition, _squeeze_fight, _squeeze_minor, _squeeze_arc, _squeeze_checks, _squeeze_present)


def _fit(pack):
    """Сначала укорачиваются сроки, затем замечания; ошибки свёртки не трогаются."""
    while _size(pack) > TARGET_BYTES and len(pack.get("due") or []) > 3:
        pack["due"].pop()
    if _size(pack) > TARGET_BYTES:
        pack.pop("style", None)  # read the literary skill once; no need to repeat an example
    while _size(pack) > HARD_BYTES and len(pack.get("checks") or []) > 3:
        pack["checks"].pop(0)
    if _size(pack) > HARD_BYTES:            # образец манеры — первым из необязательного
        pack.pop("style", None)

    while _size(pack) > HARD_BYTES and len((pack.get("canon") or {}).get("items") or []) > 1:
        pack["canon"]["items"].pop()
    for answer in (pack.get("recall") or {}).get("answers") or []:   # полный ответ — в файле
        if _size(pack) > HARD_BYTES and len(answer.get("top") or []) > 1:
            answer["top"] = answer["top"][:1]
    # s11.text.062: NEXT 33 КБ при пределе 17 — бой, сроки, канон и присутствующие разрослись. Полное — в
    # GM_BRIEF; здесь — ужатое по порядку, пока не влезет.
    for step in _SQUEEZE:
        if _size(pack) <= HARD_BYTES:
            break
        step(pack)
    if _size(pack) > HARD_BYTES:   # сам пакет за пределом и ужать нечего — сказать игроку
        from . import limits
        item = {"key": "next", "what": f"пакет хода NEXT (байт): {_size(pack)} из {HARD_BYTES}",
                "acts": [limits.ACT_CLOSE, limits.ACT_TRIM, limits.ACT_RAISE], "over": True}
        near = pack.setdefault("limits", {"items": [], "tell": True,
                                          "rule": "Предел близко. Скажи игроку ОДНОЙ короткой строкой вне игры после "
                                                  "сцены: что подходит к пределу и варианты из acts; выбор игрока исполни."})
        near["items"].append(item)
    return pack


def _write(state_dir, pack):
    path = Path(state_dir) / PATH
    body = _body(pack)
    if path.is_file() and path.read_text(encoding="utf-8") == body:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return True


SOURCE_TURN = re.compile(r"(?<![\w.])s(\d{2,})\.text\.\d{3,4}(?![\w.])")


def _attach_source_routes(state_dir, pack):
    """Bounded existing primary-file routes. A path is not a verified claim."""
    root = Path(state_dir)
    ids = {}

    def add(value):
        if isinstance(value, str):
            for m in SOURCE_TURN.finditer(value):
                ids.setdefault(m.group(), int(m.group(1)))

    add(pack.get("cursor"))
    for person in (pack.get("present") or {}).values():
        for fact in (person.get("current_facts") or {}).get("facts", []):
            add(fact.get("source"))
        for snapshot in (person.get("state_snapshot") or {}).values():
            add(snapshot.get("source"))
        for cue in (person.get("portrayal") or {}).values():
            add(cue.get("source"))
        for item in person.get("past") or []:
            add(item)
    for entity in (pack.get("scene_facts") or {}).get("items", []):
        for fact in entity.get("facts", []):
            add(fact.get("source"))
    for answer in (pack.get("recall") or {}).get("answers", []):
        for hit in answer.get("top", []):
            add(hit.get("id"))

    if not ids or _size(pack) >= TARGET_BYTES:
        return
    ceiling = min(TARGET_BYTES, _size(pack) + 4096)
    routes = {}
    pack["source_routes"] = {"as_of": pack.get("cursor"), "turns": routes,
                            "rule": "Открой нужные источники одним пакетом; путь не подтверждает содержание. "
                                    "Пропущенный ID ищи адресно."}
    for turn, session in list(ids.items())[:32]:
        direct = f"archive/turns/s{session:02}/{turn}.md"
        journal = f"archive/session-{session:03}-turns.jsonl"
        if (root / direct).is_file():
            routes[turn] = direct
        elif (root / journal).is_file():
            routes[turn] = f"{journal}#{turn}"
        if _size(pack) > ceiling:
            routes.pop(turn, None)
            break
    if not routes:
        pack.pop("source_routes", None)


def _attach_episode_sources(state_dir, pack, last_played):
    """Optional chronological pointers, never duplicate prose or displace required data."""
    context = pack.get("scene_context")
    if (not context or pack.get("fold_errors") or pack.get("state_errors")
            or (pack.get("lag_status") or {}).get("write_allowed") is False
            or context.get("as_of") != pack.get("cursor")
            or not last_played or last_played.get("id") != pack.get("cursor")
            or last_played.get("place") != pack.get("place")
            or _size(pack) >= TARGET_BYTES):
        return
    root = Path(state_dir)
    try:
        from .episode import Episode
        episode = Episode(root, pack, {last_played["id"]: last_played})
        rows = []
        for ident in episode.recent:
            session = int(ident.split(".")[0][1:])
            direct = f"archive/turns/s{session:02}/{ident}.md"
            journal = f"archive/session-{session:03}-turns.jsonl"
            if (root / direct).is_file():
                path = direct
            elif (root / journal).is_file() and ident != last_played["id"]:
                path = f"{journal}#{ident}"
            elif ident == pack.get("cursor"):
                from .overlay import blob_sha
                raw = (root / "recovery/TURN.json").read_bytes()
                if blob_sha(raw) != pack.get("turn_file") or json.loads(raw).get("id") != ident:
                    continue
                path = "recovery/TURN.json"
            else:
                continue
            rows.append({"id": ident, "path": path})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return  # optional pointer cannot block fold
    if not rows:
        return
    context["episode_sources"] = rows
    while rows and _size(pack) > TARGET_BYTES:
        rows.pop(0)
    if not rows:
        context.pop("episode_sources", None)


def attach_narrative(pack, chapter):
    if chapter is not None:
        from .preflight import NARRATIVE_RULE, ADAPTIVE_NARRATIVE_RULE
        pack["narrative"] = chapter
        pack["preflight"] = ADAPTIVE_NARRATIVE_RULE if authorial.enabled(pack.get("next_id")) else NARRATIVE_RULE


def attach_advice(pack, advice):
    """Advisory text never squeezes out facts, deadlines or a playable scene."""
    pack.pop("deepseek_advice", None)
    if (advice and not pack.get("fold_errors") and not pack.get("state_errors")
            and advice["as_of"] == pack.get("cursor") and advice["turn_sha"] == pack.get("turn_file")):
        pack["deepseek_advice"] = advice
        if _size(pack) <= TARGET_BYTES:
            return True
        pack.pop("deepseek_advice")
    return False


def write(state_dir, hot, brief, checks, always_present=(), happened=None, echoed=None, near=None, recall=None,
          news=None, extra=None, last_played=None):
    chapter = narrative.context(narrative.load(state_dir), hot.get("narrative"), hot.get("cursor", {}).get("id"))
    pack = build(hot, brief, checks, lore.load(state_dir), always_present, directives.view(state_dir, hot),
                 happened=happened, echoed=echoed, near=near, recall=recall, news=news,
                 extra={**(extra or {}), "narrative": chapter})
    _attach_source_routes(state_dir, pack)
    # Continue from the confirmed scene, within the existing context budget.
    # Neither a scene summary nor a draft from Gemma is its source.
    context = pack.get("scene_context")
    if context and not pack["fold_errors"] and authorial._pair(pack["next_id"]) >= authorial.FREE_PROSE_START:
        shiki = hot.get("shiki") or {}
        snapshot = {key: _short(shiki[key], 400) for key in authorial.SHIKI_SCENE_FIELDS
                    if isinstance(shiki.get(key), str) and shiki[key].strip()}
        if snapshot:
            context["shiki"] = {"source": "recovery/HOT.json#shiki", **snapshot}
            if _size(pack) > TARGET_BYTES:
                context.pop("shiki")
        if (last_played and last_played.get("id") == context["as_of"]
                and last_played.get("place") == pack["place"]):
            prose = authorial.scene_prose(last_played)
            if prose:
                context["prose"] = prose
                if _size(pack) > TARGET_BYTES:
                    context.pop("prose")
    # Optional Qwen advice is source-bound, expires, and cannot displace memory or rules.
    from .qwen_bridge import advice_for_pack
    advice = advice_for_pack(state_dir, pack)
    if advice and _size(pack) < TARGET_BYTES:
        pack["qwen_advice"] = advice
        if _size(pack) > TARGET_BYTES:
            pack.pop("qwen_advice", None)
    # Optional independent dramaturgy, after canonical context and Qwen.
    from .deepseek_bridge import advice_for_pack as deepseek_advice_for_pack
    attach_advice(pack, deepseek_advice_for_pack(state_dir, pack))
    # Optional literary proposal: cannot evict canon or Qwen evidence.
    from .gemma_bridge import draft_for_pack
    literary = draft_for_pack(state_dir, pack)
    if literary and _size(pack) < TARGET_BYTES:
        pack["gemma_draft"] = literary
        if _size(pack) > TARGET_BYTES:
            pack.pop("gemma_draft", None)
    _attach_episode_sources(state_dir, pack, last_played)
    _write(state_dir, pack)
    return pack


def write_blocked(state_dir, cursor, errors, *, kind="fold_errors", rule):
    """Свёртка не прошла: вместо старого пакета — сама ошибка."""
    path = Path(state_dir) / PATH
    try:
        pack = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pack = {"schema": "npr-next/1"}
    pack["cursor"] = cursor
    pack[kind] = list(errors)
    if pack.get("scene_context"):
        pack["scene_context"].pop("prose", None)
        pack["scene_context"].pop("shiki", None)
        pack["scene_context"].pop("episode_sources", None)
    pack["blocked_rule"] = rule
    if any("разросся" in str(e) for e in errors):   # предел памяти: игрок должен знать сразу
        from . import limits
        pack["limits"] = {"items": [{"key": "hot", "what": "оперативная память переполнена — память после ходов "
                                                           "не обновляется", "acts": [limits.ACT_TRIM, limits.ACT_CLOSE,
                                                                                     limits.ACT_RAISE], "over": True}],
                          "tell": True,
                          "rule": "Скажи игроку сейчас одной строкой вне игры: память не обновляется из-за предела, "
                                  "и предложи варианты из acts; выбор игрока исполни. Ходы не потеряны."}
    pack.pop("deepseek_advice", None)
    _write(state_dir, pack)
    return pack

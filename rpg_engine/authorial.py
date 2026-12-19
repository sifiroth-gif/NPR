"""Authorial v2: player-approved transition after s38.text.058 (2026-12-09).
Historical turns retain historical validation. No world/character facts change.
"""
import re
from pathlib import Path

START = (38, 59)
CURSOR = (38, 58)
SOURCE = "09.12.2026: Если какие-то мешают удаляй и удаляй старые инструкции если они больше не нужны"
RULE = ("Авторская личность v2: арбитр, писатель, хранитель; писателю только видимая ситуация. "
        "Читатель видит людей, пространство и значимое действие, а не иллюстрированный отчёт. "
        "Нет квот страха, жестов или слов. Исходы, знания, воля NPC и свобода Шики неизменны.")

NOVEL_START = (41, 46)
NOVEL_RULE = ("Интерактивный психологический роман: сцена первична, ход — сохранение. "
              "Продолжай историю: личный смысл, эмоции, голоса, ремарки, достоверный источник знания. "
              "Повседневность — самостоятельная часть романа; темп задаёт игрок. "
              "Арбитр → писатель → хранитель; без квот. Исходы, знания, воля NPC и свобода Шики неизменны.")

# Second transition: the player's 14.12.2026 correction after s43.text.093.
# It retires stale formatting instructions only in the live projection.
LITERARY_CURSOR = (43, 93)
LITERARY_START = (43, 94)
LITERARY_SOURCE = "14.12.2026: просьба убрать устаревшие директивы о вёрстке и автоматически напоминать о литературности каждой заявки"
LITERARY_REMINDER = (
    "Каждая заявка: цельная художественная проза, значимые описания, эмоции NPC и Шики по их характерам, "
    "движения и интонации в курсивных ремарках, индивидуальные голоса, причинное развитие и драматургия. "
    "Только книжный диалог с ясным говорящим через авторскую речь; без ярлыков «Имя:» перед репликой. "
    "Проверь и отредактируй всю сцену до допуска и CAS. Исходный player дословен; "
    "эмоциональная конкретизация не добавляет выборов Шики."
)
LITERARY_RULE = NOVEL_RULE + " " + LITERARY_REMINDER
# Player correction at the S43 → S44 handoff.
PSYCHOPHYSIOLOGY_START = (43, 100)
PSYCHOPHYSIOLOGY_RULE = LITERARY_RULE + (" Выборочные психофизиологические детали NPC и Шики: мимика, микродвижения, дыхание, интонация в значимые моменты; без перечислений, диагностических догадок и квот.")

LITERARY_REVISIONS = {
    # Old screenplay label mandate; the book-dialogue rule already preserves attribution.
    "dir_c16336cc41cdbdb6": None,
    # Earlier literal speech restriction superseded by semantic-v1 + delegated emotion.
    "dir_66dfcbb14cff6402": "Сохраняй смысл и все заявленные действия Шики; литературная редактура и раскрытие эмоций разрешены без новых существенных решений. Подробно разыгрывай заявленные медицинские процедуры.",
}

# Exact obsolete directive IDs; the surviving substance is consolidated, not lost.
REVISIONS = {
    "dir_cb0a641145221bf0": "Адаптивная авторская личность v2: психологизм, эмоции, драматургия и самостоятельный мир. Лавкрафт и регистр Сюна — уместные инструменты, не обязательный тон каждого эпизода; близость, радость, юмор и спокойствие полноценны. Без придуманной ауры, новых механик или управления Шики; облик при встрече или перемене.",
    "dir_dc4dac07170b0d0b": "Увиденное и узнанное о Шики может менять людей, их решения и дальнейшую жизнь. Реакция зависит от характера, опыта и ситуации; страх, привычка, привязанность, отвращение, интерес и равнодушие равно допустимы. Не создавать реакцию по счётчику.",
    "dir_f25295b890251167": "Мастер не подыгрывает: заявка — намерение, исход решает мир; уступка NPC имеет самостоятельную причину и цену. Влияние Шики выражается в обоснованных поступках, а не автоматическом согласии или похвале.",
    "dir_c596b8d3c9a344da": "Конфликт не сглаживать: реальные угрозы, подозрения и чужие цели сохраняются до причинной перемены, поступка, цены или кости. Одно доброе дело не снимает автоматически вражду. Проза живая, предметная, с естественной развязкой; не протокол и не перечень путей.",
    "dir_0c1010ed5cab2513": None,
    "dir_5a11f2580d1c6431": "Литературно воплощай все заявленные действия и слова Шики; не добавляй решений за игрока.",
    "dir_bc0fedfee959848f": "Значимые сцены, включая разговоры, раскрывай полноценной прозой. Содержательная редактура полного черновика проверяет живость, точность, перспективу и исход; объём и художественные средства зависят от сцены.",
    "dir_0623f42c5c33792e": None,
}

# Player correction of 15.12.2026 after s45.text.023: preserve historical source,
# retire the two active pacing mandates in the live projection only.
PACING_CURSOR = (45, 23)
PACING_START = (45, 24)
PACING_SOURCE = "15.12.2026: Да, вноси и вообще убери инструкции про сжатие рутины и движение дальше. Я вполне себе способен об этом написать в запросе. Если бытовые и рутинные сцены станут интересными потребность в их сворачивании отпадет"
# Same cutover: 15.12.2026, shared authorship correction, after s45.023.
SHARED_SOURCE = "15.12.2026: Все что касается жёстких ограничений на автономию Шики, снимай. Я даю Шики фразу и действие, а остальное на тебе. Действия Шики лишь намерение его успешность или не успешность на тебе, тебе решать. Все фразы и действия могут быть прерваны миром и/или НПС."
PACING_REVISIONS = {
    "dir_a00a524851f6e23a": "Многоэтапные намерения раскрывай развёрнутыми сценами; мир может прервать их, Шики самостоятельно продолжает действовать и говорить по характеру.",
    "dir_81753dfb64b4beee": "Боевой референс s44.046: предметная хореография, удары, уклонения, перехваты, пространственная непрерывность и реакции. Автор ведёт Шики по намерению и характеру, включая прерывания; при явном запросе непосредственного управления даёт тактическое окно.",
    "dir_2e7aacc64dcfb00d": "Игрок задаёт намерение Шики, автор самостоятельно развивает его речь, мысли, поступки и решения по характеру и истории. Мир и NPC могут прервать любое слово или действие; исход определяется причинностью и механикой. Прямая поправка игрока приоритетна.",
    "dir_381668290db8bdf0": "Подробно разыгрывай медицинские процедуры, сохраняя характер Шики и правдоподобный исход намерения.",
    "dir_2ab35a7b158a3beb": "Повседневность имеет самостоятельную художественную ценность. Разговоры, тренировки, работа, дорога и отдых — полноценные сцены; монтаж и скачок времени только по явной заявке игрока. Не ускоряй ради сюжета. Исследование выдаёт все доступные сведения без искусственных препятствий.",
    "dir_6a9adad62739dcf7": "Отношения, включая повседневность, веди развёрнуто, с эмоциями, поступками и взаимным выбором. Карин сохраняет самостоятельное дело, голос и право быть близкой с Шики.",
}

# The experiment lasted exactly s45.024. The player retains conscious agency.
EMBODIED_CURSOR = (45, 24)
EMBODIED_START = (45, 25)
EMBODIED_SOURCE = "15.12.2026: Давай оставим бытовые действия, мысли у тебя. А реплики, можешь их редактировать, вопросов нет, решения, и заявки на действия на мне. Как в днд. / Я префронтальная кора Шики, сознание если угодно, а ты вся остальная нервная система и тело."
EMBODIED_REVISIONS = {
    "dir_8792b08d593a4098": "Многоэтапные намерения раскрывай развёрнуто; мир вправе прервать их, новый осознанный выбор принадлежит игроку.",
    "dir_4ce84d012e7596d0": "Боевой референс s44.046: предметная хореография, удары, уклонения, перехваты, пространственная непрерывность и реакции. Игрок задаёт боевые намерения; ведущий определяет исход и прерывания, даёт окно следующего выбора.",
    "dir_2814699b67333327": "Игрок — сознательная воля Шики: реплики, намеренные действия и решения. Автор — мысли, эмоции, память, ощущения, мимика, интонации, рефлексы, автоматизмы и бытовые действия. Речь редактируется по смыслу, новых реплик и осознанных решений не добавляй. Мир может прервать намерение; исход и цена — ведущему. Метафора префронтальной коры и остального тела.",
}

def _pair(ident):
    match = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(ident or ""))
    return tuple(map(int, match.groups())) if match else (0, 0)

FREE_PROSE_START = (44, 27)
FREE_PROSE_RULE = ("Сцена первична. Арбитр → писатель → хранитель; техническая запись после прозы. "
                   "Повседневность — полноценная сцена. Не ускоряй её ради сюжета; монтаж и скачок времени только по явной заявке игрока.")
SHARED_RULE = FREE_PROSE_RULE + " Шики — герой совместного авторства: заявка задаёт намерение, автор свободно продолжает речь, мысли, действия и решения по характеру; любое намерение может быть прервано миром."


EMBODIED_RULE = FREE_PROSE_RULE + " Игрок — сознательная воля Шики, автор — внутренний мир, тело, автоматизмы и быт. Реплики редактируй по смыслу; новые слова и решения — игроку. Мир может прервать любое намерение."

EMBODIED_FORM = (
    "Игрок — воля Шики. Он определяет намерения, сознательные поступки и реплики. "
    "Ведущий — тело и внутренняя жизнь Шики: мысли, чувства, память, ощущения, рефлексы и быт. "
    "Подхвати его состояние из предыдущей сцены и scene_context, даже при короткой заявке. "
    "Оно меняет то, что Шики замечает, как говорит и как исполняет задуманное. "
    "Драматургия растёт из самостоятельных дел NPC и отношений. Разыграй, как услышанное и сделанное "
    "меняет следующий поступок и отзывается дальше. Дай увидеть место, облик, предметы и движение "
    "в авторской прозе из восприятия Шики. "
)

DARK_RESET_START = (48, 30)
DARK_FORM = "Мрачное фэнтези. Авторская сцена по актуальному литературному навыку. Игрок — воля Шики; его речь литературно воплощена без изменения смысла. Дата, место, Ход Шики."

def reset_pack(pack):
    """Retire accumulated editorial instructions, retaining the archived facts."""
    if _pair(pack.get("next_id")) >= DARK_RESET_START:
        pack["form"] = DARK_FORM
        for key in ("directives", "style", "scene_review", "prose"):
            pack.pop(key, None)
    return pack


def rule_for(ident):
    if _pair(ident) >= DARK_RESET_START:
        return DARK_FORM
    if _pair(ident) >= EMBODIED_START:
        return EMBODIED_RULE
    if _pair(ident) >= PACING_START:
        return SHARED_RULE
    if _pair(ident) >= FREE_PROSE_START:
        return FREE_PROSE_RULE
    if _pair(ident) >= PSYCHOPHYSIOLOGY_START:
        return PSYCHOPHYSIOLOGY_RULE
    if _pair(ident) >= LITERARY_START:
        return LITERARY_RULE
    return NOVEL_RULE if _pair(ident) >= NOVEL_START else RULE


def enabled(ident):
    return _pair(ident) >= START

def active_cursor(hot):
    return _pair((hot.get("cursor") or {}).get("id")) >= CURSOR


SKILL_DIR = Path(__file__).resolve().parents[1] / "skills/dark-literary-gm"
SCENE_PROSE_CHARS = 1400
SHIKI_SCENE_FIELDS = ("body", "equipment")


# Several generations of published headings coexist in the archive.
HEADING = re.compile(r"(?im)^(?:\*\*[^\n]*\d{4}[^\n]*\*\*|"
                     r"(?:понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)\b[^\n]*\d{4}[^\n]*|"
                     r"<(?P<tag>caption|text)\b[^>]*>[^\n]*\d{4}[^\n]*</(?P=tag)>)[ \t]*$")


def published_scene(gm):
    """Only the public dated scene. Never caller, leading OOC or a partial tail."""
    if not isinstance(gm, str) or not gm.rstrip().endswith("**Ход Шики.**"):
        return None
    match = HEADING.search(gm)
    return gm[match.start():].rstrip() if match else None


def scene_prose(turn):
    """A verbatim tail of the published scene, without player or arbiter data."""
    ident, gm = turn.get("id"), turn.get("gm")
    if not ident or not isinstance(gm, str) or turn.get("kind") in ("ooc", "technical", "void"):
        return None
    prose = gm.strip().removesuffix("**Ход Шики.**").rstrip()
    heading = re.search(r"(?m)^(?:\*\*[^\n]*\d{4} года[^\n]*\*\*|<caption>[^\n]+</caption>)"
                        r"\n\s*\*[^\n]+\*\n", prose)
    if heading:
        prose = prose[heading.end():].lstrip()
    prose = prose.rsplit("\n\n***\n\n", 1)[-1]
    if len(prose) > SCENE_PROSE_CHARS:
        start = prose.find("\n\n", len(prose) - SCENE_PROSE_CHARS)
        prose = prose[start + 2:] if start != -1 else prose[-SCENE_PROSE_CHARS:]
    return {"turn": ident, "quote": prose} if prose else None


LITERARY_FOCI = frozenset({"dialogue", "ensemble", "ordinary", "intimate", "embodied", "investigation", "uncanny", "combat"})


def reference_material(pack, *, combat=False, focus=None, classic_id=None):
    """Give the writer complete appropriate examples; a medium is not a genre.

    Ordinary interactions get the compact approved library, not the hospital
    horror scene merely because a communicator happens to be present.
    """
    if focus is not None and focus not in LITERARY_FOCI:
        raise ValueError("unknown literary focus")
    routes = ((pack.get("capabilities") or {}).get("scene_hint") or {}).get("routes") or []
    if combat or focus == "combat" or pack.get("reaction_window") or (pack.get("fight") or {}).get("active"):
        classic, sample = "L2", "combat-player-reference.md"
    elif focus == "embodied" or (not focus and "medical" in routes):
        classic, sample = "L4", "embodied-drama-reference.md"
    elif focus == "uncanny":
        classic, sample = "L5", "ward19-player-reference.md"
    elif focus == "investigation":
        classic, sample = "L1", "arkham-player-reference.md"
    else:
        # The complete player-approved references 1–3 allow the writer to
        # choose the relevant method, including quiet ordinary conversation.
        classic = "L4" if focus == "intimate" else "L1" if focus == "ensemble" else "L3"
        sample = "player-references-1-3.md"
    if classic_id:
        if classic_id not in {"L1", "L2", "L3", "L4", "L5"}:
            raise ValueError("unknown literary source")
        classic = classic_id
    root = SKILL_DIR / "references"
    library = (root / "horror-masters.md").read_text(encoding="utf-8")
    excerpt = re.search(rf"(?ms)^## {classic} — .*?(?=^## |\Z)", library)
    if excerpt is None:
        raise ValueError(f"literary reference {classic} unavailable")
    return excerpt.group().strip(), (root / sample).read_text(encoding="utf-8")

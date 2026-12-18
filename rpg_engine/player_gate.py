"""Independent, fail-closed player-input coverage check for new Shiki turns.

The JS chat gate and this Python admission check share regression fixtures.
Legacy mode uses normalized verbatim tokens and lexical anchors. Semantic
mode checks ordered visible evidence and attribution, with an explicit editor
review of meaning and agency. Neither is a semantic oracle. No history is rewritten or rejected
retroactively. This module never writes state.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

CUTOVER = (34, 53)
EXEMPT = {"ooc", "technical", "void"}
WORD = re.compile(r"[а-яёa-z0-9]+", re.I)
SCENE_DELEGATION = re.compile(r"^(?:дальше по игре[ ,.!…]+пропиши эту сцену[ ,.!…]+можешь говорить за шики|дальше[ ,.!…]+можешь использовать право управлять речью шики)[.!…\s]*$", re.I)
PACING = re.compile(r"^(?:ну\s+)?(?:дальше(?:\s+по\s+(?:игре|сцене))?\s+до\s+(?:следующего\s+)?события(?:[,\s]+не\s*обязательно\s+сюжетного)?(?:[.!…]\s*ничего(?:\s+же)?\s+не\s+происходит(?:\s+как\s+такового)?)?|дальше\s+по\s+(?:игре|сцене)[,\s]+как[ -]то\s+мы\s+(?:долго\s+тут|тут\s+долго)|дальше(?: по (?:игре|сцене))?|далее|продолжай|продолжить|продолжи(?: игру)?|по игре|двигай (?:игру|сюжет)|ускорь(?: время)?|перемотай(?: время)?)[.!…\s]*$", re.I)
META = re.compile(r"^(?:мастеру?|ooc|вне игры|режиссура|технически)(?:\s|:|$)", re.I)
META_TAIL = re.compile(r"(?:[,;]\s*|\s+)(?:мастеру?\s*:|а ты (?:видимо|снова|опять|забыл)|и тут ты не догада(?:ешься|ется)|в общем обыграй|не забывай(?: про| что)|но не в лоб)", re.I)
SPEECH = re.compile(r"^[ \t]*\*\*Мугами Шики:\*\*[ \t]*[—–-][ \t]*([^\r\n]*)", re.I | re.M)
LITERARY_SPEECH = re.compile(r"^[ \t]*[—–-][ \t]*([^\r\n]+?)[ \t]+[—–-][ \t]+(\*?(?:(?:тихо|спокойно|негромко|сдержанно|задумчиво|мягко|шутливо|смущ[её]нно|весело|серь[её]зно|устало|ласково|иронично|удивл[её]нно|сухо|резко|печально|радостно|неуверенно|несколько|немного|чуть|с[ \t]+(?:улыбкой|усмешкой|досадой|смешком|тревогой|шуткой|иронией|нежностью))[ \t]+)*(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил)[ \t]+(?:Мугами[ \t]+)?Шики(?:,[ \t]+[^*\r\n—–]+)?\*?)[.!?]\*?(?:[ \t]+[—–-][ \t]*([^\r\n]+))?[ \t]*$", re.I | re.M)
UI = re.compile(r"<(card|box|grid|row|col|caption|text|title|WritingBlock|AppBlock|escape)\b[^>]*>[\s\S]*?</\1>", re.I)
STOP = set("я мы и а но в во на с со к ко у из за от до по о об для же ли бы не что чтобы вот там тут это его ее их себя сам себе мне меня ему ей них еще уже потом далее дальше немного что-то как который которая котором кстати сейчас ну пожалуйста мастер если".split())
VARIANTS = [
    ["иду","идет","идти","пош","прош","направ","двин","отправ","шаг"],["выхож","выход","вышел","вышла","выхржу"],["целую","целует","целова","поцелов"],["подхож","подош","приблиз"],
    ["отхож","отош","отступ"],["возвращ","верну"],["саж","сел","присел"],["вста","подня"],
    ["бер","взя"],["даю","дает","дал","дать","пода","переда"],["срыв","сорв"],["протяг","протян","подал","передал"],["отда","отдал","передал"],
    ["смеш","усмех","хмык","рассме"],["шутк","шутл"],["прохож","прош","проход"],["смотр","гля","взгляд"],["осматр","осмотр","обслед"],
    ["рассматр","рассмотр","разгля"],["кива","кив"],["снима","сня"],["надева","надел"],
    ["пью","выпил","глот"],["говор","сказ","произн"],["спраш","спрос"],["ищу","ищет","искал","искать","поиск"],["жду","ждет","ждал","дождал","ожида"],["чита","проч"],
    ["откры","распах"],["закры","затвор"],["лож","полож","улож"],["леч","исцел","восстанов"],
    ["меч","клин","дзанпакто"],["тринадцат","xiii"],["трет","треть","iii"],
]
ATTEMPT = re.compile(r"попыт|начал|потян|не смог|не успел|помеш|прерва|намерев|останов", re.I)
# Historical coverage receipts use the original matcher, as in player_gate.js.
DELEGATE = re.compile(r"рассказыва|объясня|говор|отвеча|делегир|расскажи|объясни|перескаж|представля|прямой\s+речью\s+рассказ", re.I)


def delegates_speech(action):
    """Only explicit speaking instructions give the live writer a voice.

    The historical matcher also matches the noun «разговор», including
    in a silent recollection. Do not reinterpret already accepted receipts.
    """
    text = " ".join(action.lower().replace("ё", "е").split())
    return bool(re.search(
        r"(?<!не )\b(?:рассказываю|расскажи|пересказываю|перескажи|объясняю|объясни|"
        r"говорю|представляюсь|отвечаю (?:вслух|словами)|делегирую (?:тебе )?(?:речь|реплики|ответ)|"
        r"можешь говорить за шики|прямой речью рассказ)\b", text))


def required(turn):
    """Only newly admitted play turns; archived sources remain readable."""
    m = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(turn.get("id", "")))
    return (bool(m) and tuple(map(int, m.groups())) >= CUTOVER
            and turn.get("kind") not in EXEMPT)


def words(s):
    return WORD.findall(s.lower().replace("ё", "е"))


def _game_source(source):
    # Strip an explicit leading OOC-to-game boundary; retain original turn.player.
    return re.sub(r"^[ \t\r\n]*(?:(?:мастеру?|ooc|вне игры|режиссура|технически)(?:[ \t]|:|\r?\n)[\s\S]*?\r?\n[ \t]*)?по игре[ \t]*:[ \t]*", "", source, count=1, flags=re.I)


def units(source):
    source = _game_source(source)
    result = []
    def add(raw, kind):
        s = raw.strip()
        if not s or not words(s) or PACING.fullmatch(s) or META.match(s):
            return
        if kind == "action":
            m = META_TAIL.search(s)
            if m:
                s = s[:m.start()].strip()
        if s and words(s):
            result.append({"type": kind, "source": s})
    at = 0
    for m in re.finditer(r"#[^#]*#", source):
        add(source[at:m.start()], "speech")
        add(m.group()[1:-1], "action")
        at = m.end()
    add(source[at:], "speech")
    return result


def near(a, b):
    if a == b:
        return True
    if min(len(a), len(b)) < 5 or abs(len(a)-len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return (a[i+1:] == b[i+1:] or
                (a[i:i+2] == b[i:i+2][::-1] and a[i+2:] == b[i+2:]))
    return a[i+1:] == b[i:] if len(a) > len(b) else a[i:] == b[i+1:]


def anchor(a, b):
    return (near(a, b) or (min(len(a), len(b)) >= 4 and a[:4] == b[:4])
            or any(any(a.startswith(x) for x in group)
                   and any(b.startswith(x) for x in group) for group in VARIANTS))


def _mask(match):
    return re.sub(r"[^\r\n]", " ", match.group())


def _semantic(turn, gm, parts, errors, scene_delegation):
    """Check evidence and attribution; semantic fidelity is an editorial judgment."""
    cov = turn["coverage"]
    rows = cov.get("units")
    # Unmarked natural-language action: explicit editorial classification.
    parts = [dict(u, type="action") if (u["type"] == "speech" and isinstance(rows, list) and i < len(rows) and isinstance(rows[i], dict) and rows[i].get("kind") == "action" and rows[i].get("source") == u["source"] and not re.match(r'^[—–"«]', u["source"])) else u for i, u in enumerate(parts)]
    errors = list(errors)
    count = sum(u["type"] == "action" for u in parts)
    def result():
        return {"ok": not errors, "errors": errors, "units": parts,
                "actions": count, "mode": "semantic-v1"}
    review = cov.get("review")
    match = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(turn.get("id", "")))
    shared = bool(match and tuple(map(int, match.groups())) == (45, 24))
    embodied = bool(match and tuple(map(int, match.groups())) >= (45, 25))
    if (not isinstance(review, dict) or review.get("faithful") is not True
            or review.get("character_consistent" if shared else "no_new_choices") is not True
            or not isinstance(review.get("reason"), str) or not review["reason"].strip()):
        errors.append("semantic-v1: нужна содержательная редакторская проверка смысла и субъектности")
    if not isinstance(rows, list) or len(rows) != len(parts):
        errors.append(f"semantic-v1: требуется ровно {len(parts)} свидетельств смысловых единиц")
        return result()
    # Historical shared-authorship experiment, s45.024 only.
    if shared:
        for u, row in zip(parts, rows):
            src = u["source"]
            if (not isinstance(row, dict) or row.get("source") != src
                    or not isinstance(row.get("meaning"), str) or not row["meaning"].strip()
                    or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()
                    or row["evidence"] not in gm or re.search(r"[<>]", row["evidence"])):
                errors.append("semantic-v1: нет точного источника, свидетельства или объяснения исхода: "+src)
                continue
            if row.get("outcome") not in ("done", "attempt", "interrupted", "reconsidered"):
                errors.append("semantic-v1: намерение требует done/attempt/interrupted/reconsidered: "+src)
        return result()
    actor = re.compile(r"^(?:Мугами[ \t]+)?Шики(?:[ \t,.:]|$)")
    named = re.compile(r"(?:^|[^а-яё])(?:Мугами[ \t]+)?Шики(?:$|[^а-яё])", re.I)
    verb = re.compile(r"(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил|пояснил|объяснил|признался|возразил|отозвался|прошептал|пробормотал|воскликнул|усмехнулся|рассмеялся|пошутил|попросил|согласился|буркнул|перебил|промолвил|улыбнулся)[ \t]+(?:Мугами[ \t]+)?Шики(?:$|[^а-яё])", re.I)
    def dialogue(line):
        return bool(re.match(r"^\s*\*\*Мугами Шики:\*\*\s*[—–-]", line, re.I)
                    or (re.match(r"^\s*[—–-]", line) and any(
                        named.search(m.group(1)) and (actor.match(m.group(1).strip()) or verb.search(m.group(1)))
                        for m in re.finditer(r"\*([^*\r\n]+)\*", line)))
                    or re.match(r"^[ \t]*[—–-][ \t]*([^\r\n]+?)[ \t]+[—–-][ \t]+((?:[^*\r\n]*?)(?:сказал|ответил|добавил|спросил|заметил|проговорил|произ[н]?[её]с|уточнил|продолжил|повторил)[ \t]+(?:Мугами[ \t]+)?Шики(?:[, .!?]|$))", line, re.I))
    lines = [(m.start(), m.end(), m.group(), dialogue(m.group()))
             for m in re.finditer(r"[^\r\n]+", gm) if m.group().strip()]
    claimed = set()
    last = -1
    for u, row in zip(parts, rows):
        src = u["source"]
        if (not isinstance(row, dict) or row.get("source") != src
                or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()
                or not isinstance(row.get("meaning"), str) or not row["meaning"].strip()):
            errors.append("semantic-v1: нет точного источника, свидетельства или смысловой сверки: "+src)
            continue
        q = row["evidence"]
        p = gm.find(q, max(0, last))
        if p < 0 or re.search(r"[<>]", q):
            errors.append("semantic-v1: свидетельство отсутствует в видимой сцене или нарушен порядок: "+src)
            continue
        touched = [l for l in lines if l[0] < p+len(q) and l[1] > p]
        full_speech = [l for l in touched if l[3] and l[2].strip() in q]
        if embodied and row.get("outcome") == "interrupted":
            # External interruption may precede the first word or movement.
            if u["type"] == "speech":
                claimed.update(l[0] for l in full_speech)
            last = p
            continue
        if embodied and row.get("outcome") not in ("done", "attempt"):
            errors.append("semantic-v1: нужен исход done/attempt/interrupted: "+src)
        if u["type"] == "speech":
            if not full_speech or any(not l[3] for l in touched):
                errors.append("semantic-v1: речь должна быть полной явно атрибутированной репликой Шики: "+src)
                continue
            claimed.update(l[0] for l in full_speech)
        else:
            if not touched or (not actor.match(q.strip()) and not full_speech):
                errors.append("semantic-v1: действие должно принадлежать Шики в видимой прозе или его ремарке: "+src)
                continue
            if row.get("outcome") not in ("done", "attempt"):
                errors.append("semantic-v1: действие требует done/attempt: "+src)
            if row.get("outcome") == "attempt" and not re.search(
                    r"попыт|начал|потян|не смог|не успел|помеш|прерва|намерев|останов|не удалось|не вышло|преград|не дал|сорвал", q, re.I):
                errors.append("semantic-v1: попытка должна быть показана явно: "+src)
            if DELEGATE.search(src):
                claimed.update(l[0] for l in full_speech)
        last = p
    if not scene_delegation and any(l[3] and l[0] not in claimed for l in lines):
        errors.append("semantic-v1: есть неохваченная реплика Шики")
    return result()


def inspect(turn):
    if not isinstance(turn, dict) or not isinstance(turn.get("player"), str):
        return {"ok": False, "errors": ["Нет исходной заявки"]}
    if turn.get("kind") in EXEMPT:
        return {"ok": True, "errors": [], "exempt": True}
    raw = turn.get("gm")
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "errors": ["Пустая сцена"]}
    source = _game_source(turn["player"])
    ooc_cursor = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(turn.get("id", "")))
    if ooc_cursor and tuple(map(int, ooc_cursor.groups())) >= (44, 30):
        for marker in re.finditer(r"[.!?…]\s+мастеру?\s*:", source, re.I):
            if source[:marker.start()].count("#") % 2 == 0:
                source = source[:marker.start()+1]
                break
    gm = UI.sub(_mask, re.sub(r"\x60{3}[\s\S]*?\x60{3}", _mask, raw))
    scene_delegation = bool(SCENE_DELEGATION.fullmatch(source.strip()))
    parts = [] if scene_delegation else units(source)
    errors = []
    if source.count("#") % 2:
        errors.append("Незакрытый # в заявке")
    cov = turn.get("coverage")
    if isinstance(cov, dict) and cov.get("mode") == "semantic-v1":
        return _semantic(turn, gm, parts, errors, scene_delegation)
    if isinstance(cov, dict) and "mode" in cov and cov["mode"] not in ("semantic-v1", "verbatim-v1"):
        return {"ok": False, "errors": ["Неизвестный режим PLAYER_GATE"]}
    spoken = []
    tags = []
    for pattern, groups in ((SPEECH, (1,)), (LITERARY_SPEECH, (1, 3))):
        for m in pattern.finditer(gm):
            if pattern is LITERARY_SPEECH:
                tags.append((m.start(2), m.end(2), m.start(1)))
            for i in groups:
                if m.group(i) is None:
                    continue
                for w in WORD.finditer(m.group(i)):
                    spoken.append((words(w.group())[0], m.start(i)+w.start(), m.start(i)+w.end()))
    spoken.sort(key=lambda x: x[1])
    count = sum(u["type"] == "action" for u in parts)
    coverage = turn.get("coverage", {})
    rows = coverage.get("actions") if isinstance(coverage, dict) else None
    if not isinstance(coverage, dict):
        errors.append("coverage: ожидается объект")
    if (count or rows is not None) and (not isinstance(rows, list) or len(rows) != count):
        errors.append(f"coverage.actions: требуется ровно {count} свидетельств действий")
    cursor = ai = si = 0
    for u in parts:
        src = u["source"]
        if u["type"] == "speech":
            expected = words(src)
            if si < len(spoken) and spoken[si][1] < cursor:
                errors.append("Речь Шики переставлена: "+src)
                continue
            actual = [x[0] for x in spoken[si:si+len(expected)]]
            if len(actual) != len(expected) or any(a != b and not (k > 0 and expected[k-1] == "по" and a == "возвращению" and b == "возвращении") for k, (a, b) in enumerate(zip(expected, actual))):
                errors.append("Речь Шики отсутствует, изменена или нарушен порядок: "+src)
            else:
                si += len(expected)
                cursor = spoken[si-1][2]
            continue
        row = rows[ai] if isinstance(rows, list) and ai < len(rows) else None
        ai += 1
        if (not isinstance(row, dict) or row.get("source") != src
                or not isinstance(row.get("evidence"), str) or not row["evidence"].strip()):
            errors.append("Нет точного свидетельства действия: "+src)
            continue
        q = row["evidence"]
        p = gm.find(q, cursor)
        if p < 0:
            errors.append("Действие отсутствует в видимой сцене или не в порядке: "+src)
            continue
        ls = gm.rfind("\n", 0, p)+1
        le = gm.find("\n", p)
        line = gm[ls:le if le >= 0 else len(gm)]
        inline = next((t for t in tags if p >= t[0] and p+len(q) <= t[1] and re.search(r"(?:^|[^а-яё])Шики(?:$|[^а-яё])", q, re.I)), None)
        manner = re.fullmatch(r"(?:с (?:шуткой|смешком|улыбкой|усмешкой|досадой|тревогой|иронией|нежностью)|(?:несколько |немного |чуть )?(?:шутливо|смущенно|смущённо|серьезно|серьёзно|тихо|спокойно|мягко|задумчиво|устало|негромко|резко|весело|ласково))", src, re.I)
        pre = inline and manner and si < len(spoken) and spoken[si][1] == inline[2] and cursor <= inline[2]
        if ((not inline and (re.match(r"^\s*(?:\*|#|>|<|—|–|-|\[)", line)
                or not re.match(r"^(?:Мугами\s+)?Шики(?:\s|[,.:])", q.strip())))
                or re.search(r"[<>]", q)):
            errors.append("Действие должно быть явным поступком Шики в прозе: "+src)
            continue
        src_words, shown = words(src), words(q)
        wanted = [w for w in src_words if len(w) >= 3 and w not in STOP]
        neg = any(w in ("не", "без") for w in src_words)
        if neg and not any(w in ("не", "без") for w in shown):
            errors.append("Утрачено отрицание действия: "+src)
        if not neg and row.get("outcome") == "done" and any(
                i > 0 and shown[i-1] == "не" and anchor(w, v)
                for w in wanted for i, v in enumerate(shown)):
            errors.append("Действие отрицается в сцене: "+src)
        if wanted and not any(anchor(wanted[0], v) for v in (shown if inline else shown[1:9])):
            errors.append("Не показан собственный поступок Шики: "+src)
        lost = [w for w in wanted if not any(anchor(w, v) for v in shown)]
        if lost:
            errors.append("Действие не покрыто по признакам "+", ".join(lost)+": "+src)
        if row.get("outcome") not in ("done", "attempt"):
            errors.append("Действие: outcome done/attempt обязателен")
        if row.get("outcome") == "attempt" and not ATTEMPT.search(q):
            errors.append("Прерванное действие не показано как попытка: "+src)
        if not pre:
            cursor = p+len(q)
    if si < len(spoken) and not scene_delegation and not any(u["type"] == "action" and DELEGATE.search(u["source"]) for u in parts):
        errors.append("У Шики появилась незаявленная речь")
    return {"ok": not errors, "errors": errors, "units": parts, "actions": count}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    args = parser.parse_args()
    result = inspect(json.loads(args.draft.read_text(encoding="utf-8")))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

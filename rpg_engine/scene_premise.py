"""Pre-writing semantic premise; the same GPT assesses and writes. No state writes."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

ASSESS = """До написания художественной сцены осмысли происходящее как писатель. Не создавай прозу и не разрешай механику заново. Рассмотри последний обмен как часть истории отношений: что в действительности происходит между конкретными людьми, почему данный поступок или слова важны именно сейчас, что каждый способен знать, чего хочет и что остаётся неопределённым. Различай установленное и интерпретацию. Внутреннюю жизнь Шики рассматривай с учётом его характера и истории, не присваивая сознательных решений. Не делай обязательными конфликт, горе или эмоциональную демонстрацию. Если разговор будничен, опиши его личный смысл, а не только предмет. Верни JSON: meaning — свободная содержательная оценка сцены с адресами источников; sources — ID действительно прочитанных опорных ходов; literary_question — краткий вопрос о художественном воплощении смысла, а не пересказ заявки. При пробеле обозначь его, не угадывай даты и знания. Оценка — гипотеза автора, не новый канон."""
WRITE = """Напиши и художественно отредактируй продолжение романа. Содержательная предпосылка ниже — исходное авторское понимание, которое можно уточнить по первоисточникам, но не заменить логистическим пересказом. Прочти приложенные оригиналы; перенеси художественный метод, не фабулу, слова или чувства их героев. Не вставляй оценку, литературные цитаты, ссылки или технические поля в роман. Сохрани волю игрока, исход арбитража, индивидуальность и границы знаний. Оцени всю сцену как литературу до публикации; техническая запись извлекается после прозы."""
ID = re.compile(r"s(\d+)\.text\.(\d+)$")
RULE_FILES = ("campaigns/shiki/GM_CORE.md", "skills/dark-literary-gm/SKILL.md")


def _pair(value):
    m = ID.fullmatch(str(value))
    if not m:
        raise ValueError("Invalid turn ID")
    return tuple(map(int, m.groups()))


def seed(packet):
    """Small navigation input for NEXT; no interpretation or new facts."""
    cursor = packet.get("cursor")
    if (not ID.fullmatch(str(cursor)) or packet.get("fold_errors") or packet.get("state_errors")
            or (packet.get("lag") or {}).get("recorded_turn", cursor) != cursor
            or (packet.get("lag_status") or {}).get("write_allowed") is False):
        return {}
    scene = packet.get("scene_context") or {}
    story = packet.get("story") or {}
    ids = [cursor]
    if scene.get("as_of") == cursor:
        ids.extend(s.get("id") for s in scene.get("episode_sources", []) if isinstance(s, dict))
    if story.get("as_of") == cursor:
        ids.extend(i for p in story.get("across_place", []) if isinstance(p, list) for i in p)
    return {"as_of": cursor, "source_ids": list(dict.fromkeys(i for i in ids if isinstance(i, str) and ID.fullmatch(i) and _pair(i) <= _pair(cursor))),
            "entrypoint": "rpg_engine.scene_premise", "stage": "assessment_before_prose"}


def evidence(data):
    """Only caller-verified published scenes, never raw HOT or hidden plans."""
    cursor = _pair(data["cursor"])
    rows = data["sources"]
    if not isinstance(rows, dict) or data["cursor"] not in rows:
        raise ValueError("The actual preceding accepted scene is required")
    for key, gm in rows.items():
        if _pair(key) > cursor or not isinstance(gm, str) or not gm.strip() or not gm.rstrip().endswith("**Ход Шики.**"):
            raise ValueError("Expected accepted public prose at or before cursor: " + key)
    return {"cursor": data["cursor"], "player": data["player"],
            "visible_outcome": data["visible_outcome"], "sources": rows,
            "established_context": data.get("established_context", {})}


def _rules(rules):
    return "\n\n".join("=== " + path + " ===\n" + rules[path] for path in RULE_FILES)


def assessment_request(data, rules=None):
    return {"system": (_rules(rules) + "\n\n" if rules is not None else "") + ASSESS,
            "user": evidence(data)}


def rules_from(root):
    return {name: (Path(root) / name).read_text(encoding="utf-8") for name in RULE_FILES}


def compose(data, assessment, reading, rules):
    """Assemble the actual writer input, not a receipt or a prose validator."""
    context = evidence(data)
    if not isinstance(assessment.get("meaning"), str) or not assessment["meaning"].strip() or not isinstance(assessment.get("literary_question"), str) or not assessment["literary_question"].strip():
        raise ValueError("An actual assessment and a literary question are required")
    sources = assessment.get("sources")
    if not isinstance(sources, list) or not sources or any(i not in context["sources"] for i in sources):
        raise ValueError("Assessment sources must be among the supplied accepted scenes")
    if not reading.get("passages") or any(not p.get("text", "").strip() for p in reading["passages"]):
        raise ValueError("Supply original literary passages, not search annotations")
    return {"system": _rules(rules) + "\n\n" + WRITE,
            "user": {"literary_premise": assessment, **context, "literary_material": reading}}


def read_atlas(bundle, question, *, context=1800):
    """Retrieve from the existing private V5 DB and open original texts."""
    root = Path(bundle).resolve()
    if not (root / "library.sqlite").is_file():
        raise FileNotFoundError("Private V5 library.sqlite is unavailable")
    sys.path.insert(0, str(root / ".e5/deps"))
    os.environ.setdefault("NPR_MEANING_MODEL", str(root / ".e5/model"))
    os.environ.setdefault("NPR_E5_THREADS", "3")
    from . import literary_graph, literary_atlas, meaning
    db = sqlite3.connect((root / "library.sqlite").as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        result = literary_graph.explore(db, question, meaning.encoder(), meaning.MODEL_ID,
            path=root / "skills/dark-literary-gm/references/literary-atlas.json", limit=3)
        candidates = [x["id"] for x in result["direct"][:1] + result["originals"][:1]]
        path = result["paths"][0] if result["paths"] else None
        if path:
            candidates.extend(result["examples"][key]["id"] for key in path["examples"])
        passages = [literary_atlas.read(db, ident, context) for ident in dict.fromkeys(candidates)]
        return {"mode": result["mode"], "comparison": path, "passages": passages}
    finally:
        db.close()


def run(data, gpt, retrieve, rules):
    """A host invokes the SAME GPT twice. The second call cannot precede composition.

    gpt(stage, messages) is supplied by the existing host, not a remote provider.
    No literary output validation, additional model, persistence or game mutation.
    """
    assessment = gpt("assessment", assessment_request(data, rules))
    reading = retrieve(assessment["literary_question"])
    return gpt("write", compose(data, assessment, reading, rules))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("assess", "write"))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--rules-root", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    rules = rules_from(args.rules_root) if args.rules_root else data["rules"]
    if args.stage == "assess":
        result = assessment_request(data, rules)
    else:
        assessment = data["assessment"]
        reading = read_atlas(args.bundle, assessment["literary_question"]) if args.bundle else data["literary_material"]
        result = compose(data, assessment, reading, rules)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

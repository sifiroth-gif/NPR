"""Literary receipt: checks evidence and exact revision, not automated aesthetics."""
from __future__ import annotations

import hashlib
import re

CUTOVER = (44, 19)
RETIRE = (44, 27)  # historical receipts only; last accepted s44.text.026
CRITERIA = ("voice", "experience", "dramaturgy", "prose", "continuity")
REFERENCES = {
    "L1": "лицо прокуратора было грозно, но глаза тревожны",
    "L2": "слышно было, как ворковали голуби",
    "L3": "Гуров отрезал себе ломоть и стал есть не спеша.",
    "L4": "неотвратимо глядел на своего сына",
    "L5": "из этого воздуха прозрачный гражданин",
    "R1": "В том-то и дело.",
    "R2": "Я ведь на твою могилу ходила.",
    "R3": "Сошлёшься на меня",
    "R4": "Мисс Дойл преуменьшает",
    "R5": "Я... Боже правый. Простите."
}
RULE = ("LITERARY_GATE literary-v1: до дельты оцени цельную прозу по обоим навыкам, "
        "конкретному отрывку и предыдущим сценам. Отбрось взаимозаменяемый голос, "
        "протокол, морализаторство, повтор композиции. Слабый текст перепиши. "
        "coverage.literary: reference, checks, text_sha256; схема docs/LITERARY_GATE.md. "
        "Исполняемый player_gate.js с main, не старый blob.")

def required(turn):
    match = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(turn.get("id", "")))
    return (bool(match) and CUTOVER <= tuple(map(int, match.groups())) < RETIRE
            and turn.get("kind") not in ("ooc", "technical", "void"))

def digest(gm):
    return hashlib.sha256(gm.encode("utf-8")).hexdigest()

def inspect(turn):
    if not required(turn):
        return {"ok": True, "errors": [], "exempt": True}
    gm = turn.get("gm")
    cov = turn.get("coverage")
    report = cov.get("literary") if isinstance(cov, dict) else None
    if not isinstance(gm, str) or not gm.strip() or not isinstance(report, dict) or report.get("mode") != "literary-v1":
        return {"ok": False, "errors": ["LITERARY_GATE: отсутствует литературная редактура literary-v1"]}
    errors = []
    if report.get("text_sha256") != digest(gm):
        errors.append("LITERARY_GATE: текст изменён после редакторской оценки")
    visible = re.sub(r"\x60{3}[\s\S]*?\x60{3}", "", gm)
    visible = re.sub(r"<(card|box|grid|row|col|caption|text|title|WritingBlock|AppBlock|escape)\b[^>]*>[\s\S]*?</\1>", "", visible, flags=re.I)
    visible = re.sub(r"^\s*\*\*Ход Шики\.\*\*\s*$", "", visible, flags=re.M)
    def specific(s):
        return isinstance(s, str) and len(s.strip()) >= 16
    def quote(q):
        return (isinstance(q, str) and len(q.strip()) >= 8 and q in visible
                and not re.search(r"[<>]|^\s*\*\*\d", q))
    ref = report.get("reference")
    if (not isinstance(ref, dict) or not isinstance(ref.get("id"), str)
            or ref["id"] not in REFERENCES or ref.get("excerpt") != REFERENCES[ref["id"]]
            or not specific(ref.get("application")) or not quote(ref.get("quote"))):
        errors.append("LITERARY_GATE: нет конкретного референса и его применения в сцене")
    checks = report.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(CRITERIA):
        errors.append("LITERARY_GATE: неполный набор критериев")
    else:
        reasons, quotes = set(), set()
        for key in CRITERIA:
            c = checks[key]
            if (not isinstance(c, dict) or c.get("ok") is not True
                    or not specific(c.get("reason")) or not quote(c.get("quote"))):
                errors.append("LITERARY_GATE: отклонён или не обоснован критерий " + key)
            else:
                reasons.add(c["reason"].strip().lower())
                quotes.add(c["quote"].strip())
        if len(reasons) != len(CRITERIA) or len(quotes) < 2:
            errors.append("LITERARY_GATE: формальная одинаковая оценка вместо разных критериев")
    return {"ok": not errors, "errors": errors}

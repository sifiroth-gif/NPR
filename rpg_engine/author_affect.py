"""Author-only projection of emotional significance; no emotion simulation."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from . import author_experience as experience
from . import author_attention as attention

SCHEMA = "npr-author-affect/1"
RELATIVE_PATH = "campaigns/shiki/author/AFFECT.json"
PATH = experience.PATH.with_name("AFFECT.json")
KINDS = frozenset({"background", "relationship", "carryover"})
PHASES = frozenset({"present", "settled"})


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def validate(data, memory):
    """Check links, not affect, importance or artistic quality."""
    notes = {n["id"] for n in experience.validate(memory)["notes"]}
    _require(isinstance(data, dict) and set(data) == {"schema", "entries"}
             and data["schema"] == SCHEMA, "affect schema")
    _require(isinstance(data["entries"], list), "affect entries")
    seen = set()
    for row in data["entries"]:
        _require(isinstance(row, dict) and set(row) ==
                 {"note", "kind", "scope", "phase", "cues"}, "affect entry")
        ident = row["note"]
        _require(isinstance(ident, str) and ident in notes and ident not in seen,
                 "affect note")
        seen.add(ident)
        _require(isinstance(row["kind"], str) and row["kind"] in KINDS, "kind")
        _require(isinstance(row["phase"], str) and row["phase"] in PHASES, "phase")
        _require(isinstance(row["scope"], str) and bool(row["scope"].strip()), "scope")
        cues = row["cues"]
        _require(isinstance(cues, list) and all(isinstance(i, str) and i in notes
                 for i in cues), "cues")
        _require(len(cues) == len(set(cues)), "duplicate cue")
        _require(row["kind"] == "relationship" or not cues,
                 "only relationships have situational cues")
    return data


def load(path=PATH, *, memory=None):
    path = Path(path)
    if memory is None:
        memory = experience.load(path.with_name("EXPERIENCE.json"))
    return validate(json.loads(path.read_text(encoding="utf-8")), memory)


def _within(note, ceiling):
    # Non-game sources can ground author self-description. Game sources
    # cannot come from a later accepted turn. This is not a source verifier.
    for source in note["sources"] + note["revisions"][-1]["sources"]:
        if source["path"].startswith("archive/turns/"):
            turn = attention._source_turn(source)
            if turn is None or attention._ordinal(turn) > ceiling:
                return False
    return True


def project(data, memory, *, cursor, cues=(), scope="writing"):
    """Read current meanings. No automatic decay, appraisal or update.

    Background and explicit carryover survive object changes. A particular
    relationship is presented only on relevant cues or direct selection.
    Settled and withdrawn interpretations are not an active perspective.
    All historical meanings remain accessible in the common experience.
    """
    validate(data, memory)
    ceiling = attention._ordinal(cursor)
    _require(ceiling is not None, "valid cursor required")
    _require(isinstance(cues, (list, tuple, set)) and
             all(isinstance(i, str) for i in cues), "cue identities")
    cues = set(cues)
    notes = {n["id"]: n for n in memory["notes"]}
    result = {"background": [], "relationship": [], "carryover": []}
    for row in data["entries"]:
        if row["phase"] != "present" or (scope is not None and row["scope"] != scope):
            continue
        note = notes[row["note"]]
        latest = note["revisions"][-1]
        if latest["status"] != "working" or not _within(note, ceiling):
            continue
        kind = row["kind"]
        matches = sorted(cues.intersection([row["note"], *row["cues"]]))
        if kind == "relationship" and not matches:
            continue
        result[kind].append({
            "id": note["id"], "title": note["title"],
            "revision": len(note["revisions"]), "current": latest,
            "sources": note["sources"], "matched_cues": matches,
        })
    return copy.deepcopy(result)


def for_scene(root, *, cursor, associations=None):
    """Optional context for the existing author; never a game gate."""
    try:
        path = Path(root) / RELATIVE_PATH
        memory = experience.load(path.with_name("EXPERIENCE.json"))
        data = load(path, memory=memory)
        focus = (associations or {}).get("focus", [])
        cues = [row["id"] for row in focus if isinstance(row, dict)
                and isinstance(row.get("id"), str)]
        result = project(data, memory, cursor=cursor, cues=cues)
        if not any(result.values()):
            return None
        return {
            "notice": ("Авторская эмоциональная перспектива, не настроение NPC, "
                       "не установленное переживание модели, не канон и не "
                       "указание менять тон, исход или судьбу персонажа. "
                       "Допускает противоречия и изменение."),
            **result,
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=PATH)
    parser.add_argument("--cursor", required=True, help="accepted game cursor")
    parser.add_argument("--cue", action="append", default=[], help="relevant experience ID")
    parser.add_argument("--scope", default="writing")
    args = parser.parse_args()
    memory = experience.load(args.path.with_name("EXPERIENCE.json"))
    data = load(args.path, memory=memory)
    print(json.dumps(project(data, memory, cursor=args.cursor, cues=args.cue,
                             scope=args.scope), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

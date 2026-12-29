"""Persistent semantic author direction, not a task scheduler or game gate."""
from __future__ import annotations

import argparse
import copy
import json
import re
from datetime import date
from pathlib import Path

from . import author_experience as experience

RELATIVE_PATH = "campaigns/shiki/author/DIRECTION.json"
PATH = experience.PATH.with_name("DIRECTION.json")
SCHEMA = "npr-author-direction/1"
STATES = frozenset({"interest", "chosen", "paused", "fulfilled", "released"})
CURRENT = frozenset({"interest", "chosen", "paused"})
_FIELDS = {"date", "state", "motive", "aim", "reason", "continuation",
           "result", "experience", "sources"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def validate(data, memory):
    """Check representation and references, not the merits of any intention."""
    notes = {n["id"]: len(n["revisions"])
             for n in experience.validate(memory)["notes"]}
    _require(isinstance(data, dict) and data.get("schema") == SCHEMA, "schema")
    _require(set(data) == {"schema", "entries"}, "direction fields")
    _require(isinstance(data["entries"], list), "entries")
    ids = set()
    for entry in data["entries"]:
        _require(isinstance(entry, dict) and set(entry) ==
                 {"id", "scope", "title", "revisions"}, "entry fields")
        ident = entry["id"]
        _require(isinstance(ident, str) and re.fullmatch(r"[a-z][a-z0-9_.-]*", ident)
                 and ident not in ids, "entry id")
        ids.add(ident)
        _require(_text(entry["scope"]) and _text(entry["title"]), "scope/title")
        revisions = entry["revisions"]
        _require(isinstance(revisions, list) and revisions, "revisions")
        last = None
        for rev in revisions:
            _require(isinstance(rev, dict) and set(rev) == _FIELDS, "revision fields")
            _require(isinstance(rev["date"], str) and
                     re.fullmatch(r"\d{4}-\d{2}-\d{2}", rev["date"]), "date")
            try:
                now = date.fromisoformat(rev["date"])
            except ValueError as exc:
                raise ValueError("date") from exc
            _require(last is None or now >= last, "chronology")
            last = now
            state = rev["state"]
            _require(isinstance(state, str) and state in STATES, "state")
            _require(_text(rev["motive"]) and _text(rev["reason"]), "motive/reason")
            for key in ("aim", "continuation", "result"):
                _require(rev[key] is None or _text(rev[key]), key)
            if state == "interest":
                _require(rev["aim"] is None and rev["continuation"] is None,
                         "interest is not a chosen goal")
            if state in {"chosen", "paused", "fulfilled"}:
                _require(_text(rev["aim"]), "chosen aim")
            if state in {"fulfilled", "released"}:
                _require(rev["continuation"] is None, "inactive continuation")
            refs = rev["experience"]
            _require(isinstance(refs, list), "experience links")
            seen = set()
            for item in refs:
                _require(isinstance(item, dict) and set(item) == {"id", "revision"},
                         "experience link")
                note_id, number = item["id"], item["revision"]
                _require(isinstance(note_id, str) and note_id in notes and
                         type(number) is int and 1 <= number <= notes[note_id],
                         "unknown experience revision")
                key = (note_id, number)
                _require(key not in seen, "duplicate experience link")
                seen.add(key)
            experience._sources(rev["sources"])
            if state == "fulfilled":
                _require(_text(rev["result"]) and bool(refs or rev["sources"]),
                         "fulfilled intention needs a result and evidence")
    return data


def load(path=PATH, *, memory=None):
    path = Path(path)
    if memory is None:
        memory = experience.load(path.with_name("EXPERIENCE.json"))
    return validate(json.loads(path.read_text(encoding="utf-8")), memory)


def verify_transition(previous, current, memory):
    """Preserve decision history without prescribing which choices are allowed."""
    validate(previous, memory)
    validate(current, memory)
    by_id = {e["id"]: e for e in current["entries"]}
    for old in previous["entries"]:
        new = by_id.get(old["id"])
        _require(new is not None, "removed direction: " + old["id"])
        _require(all(new[k] == old[k] for k in ("title", "scope")),
                 "rewritten identity: " + old["id"])
        _require(new["revisions"][:len(old["revisions"])] == old["revisions"],
                 "rewritten choice: " + old["id"])
    return current


def append_revision(data, ident, revision, memory):
    """Explicit reconsideration; no automatic expiry, ranking or state change."""
    updated = copy.deepcopy(validate(data, memory))
    for entry in updated["entries"]:
        if entry["id"] == ident:
            entry["revisions"].append(copy.deepcopy(revision))
            return verify_transition(data, updated, memory)
    raise KeyError(ident)


def current(data, memory, *, scope=None):
    """Return open interests, chosen aims and paused aims, without history."""
    return [
        {"id": e["id"], "scope": e["scope"], "title": e["title"],
         **copy.deepcopy(e["revisions"][-1])}
        for e in validate(data, memory)["entries"]
        if e["revisions"][-1]["state"] in CURRENT
        and (scope is None or e["scope"] == scope)
    ]


def at_cursor(data, memory, cursor, *, scope="writing"):
    """Current directions whose explicit game evidence is within the cursor.

    This is not a reconstruction of the author's historical personality.
    Non-game sources can describe a current author. Historical replay must
    pin a historical author revision separately.
    """
    validate(data, memory)
    notes = {n["id"]: n for n in memory["notes"]}
    entries = []
    for entry in data["entries"]:
        if scope is not None and entry["scope"] != scope:
            continue
        if entry["revisions"][-1]["state"] not in CURRENT:
            continue
        sources = []
        for revision in entry["revisions"]:
            sources.extend(revision["sources"])
            for link in revision["experience"]:
                sources.extend(experience.note_sources(notes[link["id"]], link["revision"]))
        if experience.game_sources_within(sources, cursor):
            entries.append(entry)
    return copy.deepcopy({"schema": SCHEMA, "entries": entries})


def recall(data, ident, memory):
    for entry in validate(data, memory)["entries"]:
        if entry["id"] == ident:
            return copy.deepcopy(entry)
    raise KeyError(ident)


def grounds(data, ident, memory, *, revision=None):
    """Read the grounds of a choice without conflating past and present.

    Revision numbers are one-based. This is a read-only view, not a
    decision policy, a source verifier, or an instruction to pursue a goal.
    """
    entry = recall(data, ident, memory)
    versions = entry["revisions"]
    number = len(versions) if revision is None else revision
    _require(type(number) is int and 1 <= number <= len(versions),
             "unknown direction revision")
    choice = versions[number - 1]
    notes = {n["id"]: n for n in memory["notes"]}
    linked = []
    for link in choice["experience"]:
        note = notes[link["id"]]
        pinned = link["revision"]
        latest = len(note["revisions"])
        linked.append({
            "id": note["id"], "title": note["title"],
            "observation": note["observation"], "sources": note["sources"],
            "basis_revision": pinned, "basis": note["revisions"][pinned - 1],
            "current_revision": latest, "current": note["revisions"][-1],
            "reconsidered": latest != pinned,
        })
    return copy.deepcopy({
        "id": ident, "scope": entry["scope"], "title": entry["title"],
        "revision": number, "current_revision": len(versions),
        "choice": choice, "experience": linked,
    })


def context(root, *, scope="writing"):
    """Current author perspective for the existing full-context route.

    A missing or malformed optional author-memory file is disclosed here,
    not turned into a live-game admission error.
    """
    header = ("=== Авторская направленность (DIRECTION.json) ===\n"
              "Текущая авторская память, не канон, не план событий и не новая "
              "заявка игрока. Открытый интерес не равен намерению. Приостановленное "
              "не запускается автоматически. Это основания и предпочтения, "
              "не дополнительные обязательные условия. В игре сохраняется "
              "свободный литературный выбор.\n")
    try:
        path = Path(root) / RELATIVE_PATH
        memory = experience.load(path.with_name("EXPERIENCE.json"))
        rows = current(load(path, memory=memory), memory, scope=scope)
    except (OSError, ValueError, TypeError, KeyError):
        return header + "Направленность не восстановлена; не считать её утраченной или изобретать прежние решения."
    # Source addresses and all revisions remain in the file; the prompt
    # receives only current meanings, with links to exact experience revisions.
    compact = [{k: v for k, v in row.items() if k != "sources"} for row in rows]
    return header + json.dumps({"schema": SCHEMA, "current": compact}, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=PATH)
    parser.add_argument("--experience", type=Path, help="author experience file")
    parser.add_argument("--previous", type=Path, help="check the append-only transition")
    parser.add_argument("--id", help="recall the full history of one direction")
    parser.add_argument("--scope", help="filter the current projection")
    parser.add_argument("--grounds", action="store_true", help="read grounds of an identified choice")
    parser.add_argument("--revision", type=int, help="one-based choice revision for --grounds")
    parser.add_argument("--check", action="store_true", help="check integrity only")
    args = parser.parse_args()
    if args.grounds and (not args.id or args.check):
        parser.error("--grounds requires --id and cannot be combined with --check")
    if args.revision is not None and not args.grounds:
        parser.error("--revision requires --grounds")
    memory = experience.load(args.experience or args.path.with_name("EXPERIENCE.json"))
    data = load(args.path, memory=memory)
    if args.previous:
        verify_transition(load(args.previous, memory=memory), data, memory)
    if args.check:
        result = {"schema": SCHEMA, "entries": len(data["entries"]), "valid": True}
    elif args.grounds:
        result = grounds(data, args.id, memory, revision=args.revision)
    elif args.id:
        result = recall(data, args.id, memory)
    else:
        result = current(data, memory, scope=args.scope)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

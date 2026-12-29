"""Addressable, revisable author experience; never game state or a live gate."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
from datetime import date
from pathlib import Path, PurePosixPath

PATH = Path(__file__).resolve().parents[1] / "campaigns/shiki/author/EXPERIENCE.json"
SCHEMA = "npr-author-experience/1"
_ID = re.compile(r"[a-z][a-z0-9_.-]*\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _sources(sources, *, required=False):
    _require(isinstance(sources, list) and (sources or not required), "sources")
    for item in sources:
        _require(isinstance(item, dict), "source object")
        _require(set(item) == {"commit", "path", "blob"}, "source fields")
        _require(all(isinstance(item[k], str) and _SHA.fullmatch(item[k])
                     for k in ("commit", "blob")), "source revision")
        path = item["path"]
        _require(_nonempty(path), "source path")
        p = PurePosixPath(path)
        _require(not p.is_absolute() and ".." not in p.parts
                 and "\\" not in path and p.as_posix() != ".", "source path")


TURN = re.compile(r"s(\d+)\.text\.(\d+)\Z")
GAME_SOURCE = re.compile(r"archive/turns/s(\d+)/(s\d+\.text\.\d+)\.md\Z")


def game_ordinal(value):
    match = TURN.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else None


def game_source_turn(source):
    match = GAME_SOURCE.fullmatch(source["path"])
    if match is None:
        return None
    turn = match.group(2)
    return turn if int(match.group(1)) == game_ordinal(turn)[0] else None


def note_sources(note, revision=None):
    """Cumulative explicit evidence through a chosen semantic revision."""
    upto = len(note["revisions"]) if revision is None else revision
    return note["sources"] + [s for r in note["revisions"][:upto] for s in r["sources"]]


def game_sources_within(sources, cursor):
    """Check explicit archive addresses only, not the content of other files."""
    ceiling = game_ordinal(cursor)
    _require(ceiling is not None, "valid cursor required")
    for source in sources:
        if source["path"].startswith("archive/turns/"):
            turn = game_source_turn(source)
            if turn is None or game_ordinal(turn) > ceiling:
                return False
    return True


def source_matches(source, raw):
    """Check exact UTF-8/binary bytes against a Git SHA-1 blob ID."""
    _sources([source], required=True)
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest() == source["blob"]


def validate(data):
    """Integrity of records and links, not a judgment of psychology or prose."""
    _require(isinstance(data, dict) and data.get("schema") == SCHEMA, "schema")
    notes = data.get("notes")
    _require(isinstance(notes, list), "notes")
    ids = set()
    for note in notes:
        _require(isinstance(note, dict), "note")
        _require(set(note) == {"id", "title", "observation", "sources", "revisions"}, "note fields")
        ident = note["id"]
        _require(isinstance(ident, str) and _ID.fullmatch(ident) and ident not in ids, "note id")
        ids.add(ident)
        _require(_nonempty(note["title"]) and _nonempty(note["observation"]), "observation")
        _sources(note["sources"], required=True)
        revisions = note["revisions"]
        _require(isinstance(revisions, list) and revisions, "revisions")
        last = None
        for r in revisions:
            _require(isinstance(r, dict), "revision")
            _require(set(r) == {"date", "status", "meaning", "limits", "sources", "related"}, "revision fields")
            _require(r["status"] in ("working", "withdrawn"), "status")
            _require(_nonempty(r["meaning"]) and _nonempty(r["limits"]), "meaning and limits")
            _require(isinstance(r["date"], str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["date"]), "date")
            try:
                current = date.fromisoformat(r["date"])
            except ValueError as exc:
                raise ValueError("date") from exc
            _require(last is None or current >= last, "revision chronology")
            last = current
            _sources(r["sources"])
            related = r["related"]
            _require(isinstance(related, list) and all(isinstance(x, str) for x in related), "related")
            _require(ident not in related and len(related) == len(set(related)), "related identity")
    for note in notes:
        for r in note["revisions"]:
            _require(set(r["related"]) <= ids, "unknown related note")
    return data


def load(path=PATH):
    return validate(json.loads(Path(path).read_text(encoding="utf-8")))


def verify_transition(previous, current):
    """An old observation/source is immutable; its meaning is append-revisable.

    New notes may be added together. Withdraw a reading by appending a
    revision, not by deleting the observation or its earlier meanings.
    This is an offline check, not an obligation in play.
    """
    validate(previous)
    validate(current)
    by_id = {n["id"]: n for n in current["notes"]}
    for old in previous["notes"]:
        new = by_id.get(old["id"])
        _require(new is not None, "removed note: " + old["id"])
        _require(all(new[k] == old[k] for k in ("title", "observation", "sources")),
                 "rewritten observation: " + old["id"])
        _require(new["revisions"][:len(old["revisions"])] == old["revisions"],
                 "rewritten revision: " + old["id"])
    return current


def append_revision(data, ident, revision):
    """Return a revised copy, leaving both inputs unchanged."""
    revised = copy.deepcopy(validate(data))
    for note in revised["notes"]:
        if note["id"] == ident:
            note["revisions"].append(copy.deepcopy(revision))
            return verify_transition(data, revised)
    raise KeyError(ident)


def index(data):
    """Current semantic readings only; withdrawn readings are marked."""
    return [
        {"id": n["id"], "title": n["title"], "current": copy.deepcopy(n["revisions"][-1])}
        for n in validate(data)["notes"]
    ]


def recall(data, ident):
    """Full history of a selected note and its current one-hop semantic links."""
    notes = {n["id"]: n for n in validate(data)["notes"]}
    note = notes[ident]
    related = set(note["revisions"][-1]["related"])
    related.update(n["id"] for n in notes.values() if ident in n["revisions"][-1]["related"])
    return {
        "note": copy.deepcopy(note),
        "related": [x for x in index(data) if x["id"] in related],
    }


def compare(data, identities):
    """Read selected contrasting experiences, without ranking or inference.

    Full observations and source-bound meanings remain visible, including
    withdrawn readings. The author, not the function, chooses the contrast.
    """
    notes = {n["id"]: n for n in validate(data)["notes"]}
    _require(isinstance(identities, (list, tuple)) and len(identities) >= 2,
             "select at least two experiences")
    _require(all(isinstance(ident, str) for ident in identities),
             "experience identity")
    _require(len(set(identities)) == len(identities), "duplicate experience")
    selected = []
    for ident in identities:
        if ident not in notes:
            raise KeyError(ident)
        note = notes[ident]
        selected.append({**note, "current_revision": len(note["revisions"])})
    return copy.deepcopy({"schema": SCHEMA, "cases": selected})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=PATH)
    parser.add_argument("--previous", type=Path, help="optionally check append-only transition")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--id", help="read one note including previous meanings")
    mode.add_argument("--compare", nargs="+", metavar="ID", help="read selected contrasting experiences")
    mode.add_argument("--check", action="store_true", help="only check record integrity")
    args = parser.parse_args()
    if args.compare is not None and len(args.compare) < 2:
        parser.error("--compare requires at least two IDs")
    data = load(args.path)
    if args.previous:
        verify_transition(load(args.previous), data)
    if args.check:
        result = {"schema": SCHEMA, "notes": len(data["notes"]), "valid": True}
    elif args.compare is not None:
        result = compare(data, args.compare)
    else:
        result = recall(data, args.id) if args.id else index(data)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

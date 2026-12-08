"""Public attachment and accepted progress for a sealed Shiki chapter.

The private outline runs in narrative.js before CAS. The fold needs only the
pin and opaque receipts, so the public runner never reads GM-only material.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

PATH = "recovery/NARRATIVE.json"
SCHEMA = "npr-narrative/1"
SHA = re.compile(r"[a-f0-9]{40}")
HASH = re.compile(r"[a-f0-9]{64}")
KEY = re.compile(r"[a-z][a-z0-9_-]{0,47}")
MARK = re.compile(r"[es][0-9]{2,3}")
CLUE = re.compile(r"c[0-9]{2,3}")
TURN = re.compile(r"s(\d+)\.text\.(\d+)")
WHEN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
EXEMPT = {"technical", "void", "ooc"}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _number(value):
    match = TURN.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Narrative Engine: неверный якорь хода")
    return tuple(map(int, match.groups()))


def load(state_dir):
    path = Path(state_dir) / PATH
    if not path.is_file():
        return None
    entry = json.loads(path.read_text(encoding="utf-8"))
    src = entry.get("source") if isinstance(entry, dict) else None
    if (not isinstance(src, dict) or set(src) != {"repo", "ref", "path", "blob", "digest"}
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(src["repo"]))
            or not re.fullmatch(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.GM_ONLY\.json", str(src["path"]))
            or not _matches(SHA, src["ref"]) or not _matches(SHA, src["blob"]) or not _matches(HASH, src["digest"])
            or set(entry) != {"schema", "id", "after", "source"} or entry["schema"] != SCHEMA
            or not _matches(KEY, entry["id"]) or not _matches(TURN, entry["after"])):
        raise ValueError("Narrative Engine: недействительная привязка закрытой главы")
    return entry


def context(entry, progress, cursor):
    if not entry or _number(cursor) < _number(entry["after"]):
        return None
    if not progress or progress["basis"] != entry["source"]["blob"]:
        progress = {"basis": entry["source"]["blob"], "marks": {}, "seen": [], "skips": 0, "closed": False}
    if progress["closed"]:
        return None
    return {**entry, "progress": progress}


def validate(turn):
    receipt = turn.get("narrative")
    if receipt is None:
        return
    if (turn.get("kind") in EXEMPT or not isinstance(receipt, dict)
            or set(receipt) != {"basis", "marks", "seen", "skip", "closed", "prose"}
            or not _matches(SHA, receipt["basis"]) or not _matches(HASH, receipt["prose"])
            or type(receipt["skip"]) is not bool or type(receipt["closed"]) is not bool
            or not isinstance(receipt["marks"], list) or len(receipt["marks"]) > 32
            or not isinstance(receipt["seen"], list) or len(receipt["seen"]) > 32):
        raise ValueError("Narrative Engine: недействительная квитанция")
    for row in receipt["marks"]:
        if (not isinstance(row, dict) or set(row) != {"id", "at"}
                or not _matches(MARK, row["id"]) or not _matches(WHEN, row["at"])):
            raise ValueError("Narrative Engine: неверная запись о событии")
        datetime.fromisoformat(row["at"])
    if (any(not _matches(CLUE, clue) for clue in receipt["seen"])
            or len(set(receipt["seen"])) != len(receipt["seen"])):
        raise ValueError("Narrative Engine: неверная запись о свидетельстве")
    if receipt["prose"] != hashlib.sha256(turn["gm"].encode("utf-8")).hexdigest():
        raise ValueError("Narrative Engine: проза изменилась после редактуры")


def advance(progress, turn, cursor, at, entry=None):
    """Project one accepted turn, also used for confirmed turns ahead of NEXT."""
    receipt = turn.get("narrative")
    active = context(entry, progress, cursor)
    if active and at and turn.get("kind") in EXEMPT and turn["at"] != at:
        raise ValueError("Narrative Engine: технический ход не двигает часы главы")
    if active and turn.get("kind") not in EXEMPT:
        if not receipt or receipt["basis"] != active["source"]["blob"]:
            raise ValueError("Narrative Engine: ход без квитанции закреплённой главы")
    if not receipt:
        return progress
    if entry and not active and _number(cursor) >= _number(entry["after"]):
        raise ValueError("Narrative Engine: закреплённая глава уже завершена")
    if active:
        progress = active["progress"]
    elif not progress or progress["basis"] != receipt["basis"]:
        progress = {"basis": receipt["basis"], "marks": {}, "seen": [], "skips": 0, "closed": False}
    if progress["closed"]:
        raise ValueError("Narrative Engine: повтор закрытого исхода")
    marks = dict(progress["marks"])
    previous = datetime.fromisoformat(at) if at else None
    end = datetime.fromisoformat(turn["at"])
    for row in receipt["marks"]:
        moment = datetime.fromisoformat(row["at"])
        if row["id"] in marks or (previous and moment < previous) or moment > end:
            raise ValueError("Narrative Engine: повтор события или нарушение времени")
        marks[row["id"]] = row["at"]
        previous = moment
    if receipt["closed"] and not any(row["id"].startswith("e") for row in receipt["marks"]):
        raise ValueError("Narrative Engine: развязка требует нового события")
    seen = list(progress["seen"])
    if set(seen).intersection(receipt["seen"]):
        raise ValueError("Narrative Engine: свидетельство уже показано")
    return {"basis": receipt["basis"], "marks": marks, "seen": seen + receipt["seen"],
            "skips": min(3, progress["skips"] + 1) if receipt["skip"] else 0,
            "closed": receipt["closed"]}

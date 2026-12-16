"""Read-only episode projection. Only this module dereferences writer sources."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from . import authorial, hot, overlay
from .qwen_bridge import _archive
from .scene_pipeline import _require, _text

ID = re.compile(r"s\d{2,}\.text\.\d{3,4}\b")
ACTOR = re.compile(r"[A-Za-z0-9_-]+")
# Whole turns only. Older scenes can be selected explicitly even outside this window.
RECENT_BYTES = 96000


def read_pin(state, source, private=None):
    """Use a matching state blob or a locally provisioned blob named by its SHA.

    Never follow a repo URL or read an arbitrary filesystem path from a model.
    """
    sha = source["blob"]
    _require(re.fullmatch(r"[a-f0-9]{40}", sha), "Invalid story pin")
    paths = []
    if source["repo"] == "sifiroth-gif/NPR":
        path = (Path(state) / source["path"]).resolve()
        _require(path.is_relative_to(Path(state).resolve()), "Invalid story path")
        paths.append(path)
    if private:
        paths.append(Path(private) / sha)
    for path in paths:
        if path.is_file():
            raw = path.read_bytes()
            if overlay.blob_sha(raw) == sha:
                return {"sha": sha, "content": raw.decode("utf-8")}
    if private and (Path(private) / ".git").exists():
        obj = subprocess.run(["git", "-C", str(private), "cat-file", "blob", sha],
                             capture_output=True, timeout=15)
        if not obj.returncode and overlay.blob_sha(obj.stdout) == sha:
            return {"sha": sha, "content": obj.stdout.decode("utf-8")}
    raise ValueError("Missing or stale pinned story blob: " + sha)


def journal(state, number):
    path = state / "archive" / f"session-{number:03d}-turns.jsonl"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                yield json.loads(line)


def _records(state, cursor, local):
    """Latest revision wins. OOC advances the cursor, never replaces the last scene."""
    session, _ = hot.turn_number(cursor)
    records = {}
    for number in (session - 1, session):
        for item in journal(state, number):
            if ID.fullmatch(item["id"]) and hot.turn_number(item["id"]) <= hot.turn_number(cursor):
                records[item["id"]] = item
    records.update(local)
    return records


def public_text(value):
    """Reject structural leaks. Semantics of natural-language facts remain the arbiter's job."""
    value = _text(value, "perspective")
    _require(not re.search(r"GM_ONLY|truth_zlib64|DEEPSEEK_ADVICE|QWEN_ADVICE|"
                           r'["\x27](?:hides|dice|offscreen|will|must|coverage|directives)["\x27]\s*:',
                           value, re.I), "Private field in visible packet")
    return value


class Episode:
    def __init__(self, state, nxt, local, supplement=None):
        self.state, self.nxt = Path(state), nxt
        self.local, self.supplement = local, supplement
        self.focus = self.classic = None
        self.body = {}
        self.records = _records(self.state, nxt["cursor"], local)
        self.recent = {}
        self.sources = {}
        total = 0
        place = None
        for ident in sorted(self.records, key=hot.turn_number, reverse=True):
            row = self.records[ident]
            if row.get("kind") in ("ooc", "technical", "void") or not row.get("gm"):
                continue
            if place is not None and row.get("place") != place:
                break
            # Older journals can contain technical entries without a kind.
            if ident not in local and not authorial.published_scene(row["gm"]):
                continue
            if self.recent and total + len(row["gm"].encode()) > RECENT_BYTES:
                break
            gm = self.scene(ident)
            size = len(gm.encode())
            if self.recent and total + size > RECENT_BYTES:
                break
            self.recent[ident] = gm
            place = row["place"]
            total += size
        self.recent = dict(reversed(self.recent.items()))
        _require(self.recent, "Missing published predecessor")

    def record(self, ident):
        if ident not in self.records:
            for row in journal(self.state, hot.turn_number(ident)[0]):
                if row.get("id") == ident:
                    self.records[ident] = row
        return self.records.get(ident)

    def scene(self, ident):
        _require(isinstance(ident, str) and ID.fullmatch(ident)
                 and hot.turn_number(ident) <= hot.turn_number(self.nxt["cursor"]), "Invalid source ID")
        if ident not in self.sources:
            item = self.records.get(ident) or {}
            _require(item.get("kind") not in ("ooc", "technical", "void"), "Non-scene source")
            if ident in self.local:
                gm = item.get("gm")
            else:
                try:
                    gm, _ = _archive(self.state, ident)
                except FileNotFoundError:
                    row = self.record(ident) or {}
                    _require(row.get("kind") not in ("ooc", "technical", "void"), "Non-scene source")
                    gm = row.get("gm")
            self.sources[ident] = authorial.published_scene(gm)
        _require(self.sources[ident], "No published scene for " + ident)
        return self.sources[ident]

    def visible(self, fields):
        """Arbiter supplies perspective, not source text, file paths or context dumps."""
        _require(isinstance(fields, dict) and set(fields) == {
            "setting", "shiki", "senses", "people", "boundary", "history"}, "Invalid visible fields")
        out = {k: public_text(fields[k]) for k in ("setting", "shiki", "senses", "boundary")}
        out["people"] = []
        _require(isinstance(fields["people"], list), "Invalid people")
        for person in fields["people"]:
            _require(isinstance(person, dict) and set(person) ==
                     {"name", "portrayal", "relationship", "knowledge_limit", "sources"},
                     "Invalid person fields")
            _require(isinstance(person["sources"], list), "Invalid access sources")
            for ident in person["sources"]:
                self.scene(ident)
            out["people"].append({k: public_text(v) if k != "sources" else v for k, v in person.items()})
        _require(isinstance(fields["history"], list), "Invalid history")
        out["episode"] = dict(self.recent)
        past = fields["history"] + [i for p in out["people"] for i in p["sources"]]
        out["history"] = {i: self.scene(i) for i in past if i not in self.recent}
        shiki = (self.nxt.get("scene_context") or {}).get("shiki") or {}
        # Prefer rehydrated fields when NEXT had no room for the snapshot.
        out["continuity"] = {k: public_text(shiki[k]) for k in authorial.SHIKI_SCENE_FIELDS
                             if isinstance(shiki.get(k), str) and shiki[k].strip()}
        out["continuity"].update(self.body)
        return out

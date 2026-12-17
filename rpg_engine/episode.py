"""Read-only episode projection. Only accepted prose is returned."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from . import authorial, history_access, hot, overlay
from .agent_api import require as _require

ID = re.compile(r"s\d{2,}\.text\.\d{3,4}\b")
ACTOR = re.compile(r"[A-Za-z0-9_-]+")
# Compact navigation for legacy host/NEXT only. The literary agent requests
# complete=True, without this display budget or a location boundary.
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


def _records(state, cursor, local, start=None, versions=None):
    """Latest revision wins. OOC advances the cursor, never replaces the last scene."""
    session, _ = hot.turn_number(cursor)
    records = {}
    first = min(session - 1, hot.turn_number(start)[0]) if start else session - 1
    for number in range(max(0, first), session + 1):
        for item in journal(state, number):
            if ID.fullmatch(item["id"]) and hot.turn_number(item["id"]) <= hot.turn_number(cursor):
                if not history_access.is_retracted(item, versions or {}):
                    records[item["id"]] = item
    records.update({k: v for k, v in local.items() if not history_access.is_retracted(v, versions or {})})
    return records


def public_text(value):
    """Reject structural leaks. Semantics of natural-language facts remain the arbiter's job."""
    _require(isinstance(value, str) and 0 < len(value) <= 30000 and value.strip(), "Invalid perspective")
    _require(not re.search(r"GM_ONLY|truth_zlib64|"
                           r'["\x27](?:hides|dice|offscreen|will|must|coverage|directives)["\x27]\s*:',
                           value, re.I), "Private field in visible packet")
    return value


class Episode:
    def __init__(self, state, nxt, local, *,
                 complete=False, episode_start=None):
        self.state, self.nxt = Path(state), nxt
        self.local = local
        self.body = {}
        cursor = nxt["cursor"]
        if episode_start is not None:
            _require(complete and isinstance(episode_start, str)
                     and ID.fullmatch(episode_start)
                     and hot.turn_number(episode_start) <= hot.turn_number(cursor),
                     "Invalid episode start")
        self.versions = history_access.retracted_versions(self.state)
        self.records = _records(self.state, cursor, local, episode_start, self.versions)
        self.loaded_sessions = {hot.turn_number(i)[0] for i in self.records if i not in local}
        floor = None
        if complete:
            if episode_start:
                floor = hot.turn_number(episode_start)
            else:
                # Compatibility fallback: all accepted scenes of the current
                # session, or the preceding session if it has no published scene.
                sessions = [hot.turn_number(i)[0] for i, row in self.records.items()
                            if row.get("kind") not in ("ooc", "technical", "void")
                            and ((row.get("kind") == "play" and row.get("gm"))
                                 or authorial.published_scene(row.get("gm")))]
                floor = (max(sessions, default=hot.turn_number(cursor)[0]), 0)
        self.recent = {}
        self.sources = {}
        total = 0
        place = None
        for ident in sorted(self.records, key=hot.turn_number, reverse=True):
            if floor is not None and hot.turn_number(ident) < floor:
                break
            row = self.records[ident]
            if row.get("kind") in ("ooc", "technical", "void") or not row.get("gm"):
                continue
            if not complete and place is not None and row.get("place") != place:
                break
            # Older journals can contain technical entries without a kind.
            if ident not in local and row.get("kind") != "play" and not authorial.published_scene(row["gm"]):
                continue
            if not complete and self.recent and total + len(row["gm"].encode()) > RECENT_BYTES:
                break
            gm = self.scene(ident)
            size = len(gm.encode())
            if not complete and self.recent and total + size > RECENT_BYTES:
                break
            self.recent[ident] = gm
            place = row["place"]
            total += size
        self.recent = dict(reversed(self.recent.items()))
        _require(self.recent, "Missing published predecessor")
        if episode_start:
            _require(episode_start in self.recent, "Missing published episode start")

    def record(self, ident):
        session, _ = hot.turn_number(ident)
        if ident not in self.records and session not in self.loaded_sessions:
            self.loaded_sessions.add(session)
            for row in journal(self.state, session):
                if ID.fullmatch(row["id"]) and hot.turn_number(row["id"]) <= hot.turn_number(self.nxt["cursor"]):
                    if not history_access.is_retracted(row, self.versions):
                        self.records[row["id"]] = row
        return self.records.get(ident)

    def scene(self, ident):
        _require(isinstance(ident, str) and ID.fullmatch(ident)
                 and hot.turn_number(ident) <= hot.turn_number(self.nxt["cursor"]), "Invalid source ID")
        if ident not in self.sources:
            item = self.record(ident) or {}
            _require(item.get("kind") not in ("ooc", "technical", "void"), "Non-scene source")
            if ident in self.local:
                gm = item.get("gm")
            else:
                gm = (self.record(ident) or {}).get("gm")
                if not gm and ident not in self.versions:
                    path = self.state / "archive/turns" / ident.split(".")[0] / (ident + ".md")
                    if path.is_file():
                        raw = path.read_text(encoding="utf-8")
                        _require(raw.startswith(f"# Ход `{ident}`\n"), "Archive ID mismatch")
                        gm = raw.partition("\n## Ведущий\n")[2].strip()
            self.sources[ident] = authorial.published_scene(gm)
            if not self.sources[ident] and isinstance(gm, str) and gm.strip():
                if row := self.record(ident):
                    if row.get("kind") == "play" or (row.get("review") or {}).get("agent_protocol") == "npr-agents/1":
                        self.sources[ident] = gm
        _require(self.sources[ident], "No published scene for " + ident)
        return self.sources[ident]

    def _visible_refs(self, values):
        _require(isinstance(values, list), "Invalid history pointers")
        result = []
        for value in values:
            for ident in ID.findall(value) if isinstance(value, str) else ():
                if ident in result:
                    continue
                try:
                    self.scene(ident)
                except (ValueError, KeyError):
                    continue
                result.append(ident)
        return result


    def visible(self, fields):
        """Arbiter supplies perspective, not source text, file paths or context dumps."""
        _require(isinstance(fields, dict) and {
            "setting", "shiki", "senses", "people", "boundary", "history"} <= fields.keys(), "Invalid visible fields")
        out = {k: public_text(fields[k]) for k in ("setting", "shiki", "senses", "boundary")}
        out["people"] = []
        _require(isinstance(fields["people"], list), "Invalid people")
        for person in fields["people"]:
            _require(isinstance(person, dict) and set(person) ==
                     {"name", "portrayal", "relationship", "knowledge_limit", "sources"},
                     "Invalid person fields")
            sources = self._visible_refs(person["sources"])
            person["sources"] = sources
            if not sources:
                person["relationship"] = "История отношений не подтверждена источником в этом пакете."
            out["people"].append({k: public_text(v) if k != "sources" else v for k, v in person.items()})
        out["episode"] = dict(list(self.recent.items())[-2:])
        past = self._visible_refs(fields["history"]) + [i for p in out["people"] for i in p["sources"]]
        out["history"] = {i: self.scene(i) for i in past if i not in out["episode"]}
        shiki = (self.nxt.get("scene_context") or {}).get("shiki") or {}
        # Prefer rehydrated fields when NEXT had no room for the snapshot.
        out["continuity"] = {k: public_text(shiki[k]) for k in authorial.SHIKI_SCENE_FIELDS
                             if isinstance(shiki.get(k), str) and shiki[k].strip()}
        out["continuity"].update(self.body)
        return out

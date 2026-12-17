"""Optional, derived FTS5 index for the writer's existing lexical recall.

Only normalized terms and IDs are cached. Content/retraction signatures
invalidate stale entries. The caller opens the original accepted scene.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

from . import history_access, hot
from .episode import ID


def _encoded(terms):
    # Preserve the old tokenization, including hyphens and underscores.
    return {"t" + term.encode("utf-8").hex() for term in terms}


def candidates(state, versions, ceiling, terms, tokenize):
    """Same set-intersection score and chronological tie-break as the scan."""
    folder = os.getenv("NPR_WRITER_INDEX_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
    name = str(Path(folder) / "writer-search-v1.sqlite") if folder else ":memory:"
    db = sqlite3.connect(name, timeout=1)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS indexed (name TEXT PRIMARY KEY, digest TEXT NOT NULL)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5("
                   "archive UNINDEXED, ident UNINDEXED, stems, tokenize='ascii')")
        versions_sig = json.dumps(versions, sort_keys=True, ensure_ascii=False).encode("utf-8")
        files = sorted((Path(state) / "archive").glob("session-*-turns.jsonl"), reverse=True)
        files = [p for p in files if re.fullmatch(r"session-\d+-turns\.jsonl", p.name)]
        with db:
            present = {p.name for p in files}
            for (old,) in db.execute("SELECT name FROM indexed").fetchall():
                if old not in present:
                    db.execute("DELETE FROM words WHERE archive=?", (old,))
                    db.execute("DELETE FROM indexed WHERE name=?", (old,))
            for path in files:
                raw = path.read_bytes()
                signature = hashlib.sha256(raw + b"\0" + versions_sig).hexdigest()
                previous = db.execute("SELECT digest FROM indexed WHERE name=?", (path.name,)).fetchone()
                if previous and previous[0] == signature:
                    continue
                db.execute("DELETE FROM words WHERE archive=?", (path.name,))
                rows = []
                for line in raw.decode("utf-8").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    ident = row.get("id")
                    if not isinstance(ident, str) or not ID.fullmatch(ident):
                        continue
                    if row.get("kind") in ("ooc", "technical", "void") or history_access.is_retracted(row, versions):
                        continue
                    value = " ".join(str(row.get(k) or "") for k in ("player", "gm", "line", "place"))
                    stems = " ".join(sorted(_encoded(tokenize(value))))
                    rows.append((path.name, ident, stems))
                db.executemany("INSERT INTO words(archive,ident,stems) VALUES(?,?,?)", rows)
                db.execute("INSERT OR REPLACE INTO indexed(name,digest) VALUES(?,?)", (path.name, signature))
        search = _encoded(terms)
        if not search:
            return {}
        query = " OR ".join(sorted(search))
        scores = {}
        for ident, stems in db.execute(
            "SELECT ident,stems FROM words WHERE words MATCH ? ORDER BY archive DESC,rowid", (query,)
        ):
            if hot.turn_number(ident) <= ceiling:
                score = len(search.intersection(stems.split()))
                if score:
                    scores[ident] = score
        return scores
    finally:
        db.close()

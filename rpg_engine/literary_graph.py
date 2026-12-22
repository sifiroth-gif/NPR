"""Reading paths in the private atlas. No campaign writes or prose generation.

Concepts, examples and comparisons live beside the annotated addresses. The
only computed edges are passage -> nearest note within one kind of source.
They never upgrade an annotation or serve as evidence for another comparison.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from . import literary_atlas as atlas
from .heuristic_history import stem

DEFAULT = Path(__file__).resolve().parents[1] / "skills/dark-literary-gm/references/literary-atlas.json"
RELATIONS = ("contrast", "alternative", "complement", "analogy")
STAMP = "graph:neighbors/1"


def catalog(db, path=DEFAULT):
    """Resolve editorial edges to the exact edition and span, never a fuzzy title."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    graph = data["graph"]
    if graph["schema"] != "npr-literary-graph/1":
        raise ValueError("unknown graph schema")
    concepts, links = graph["concepts"], graph["links"]
    entries = {}
    chunks = {(r["source"], r["start"], r["end"]): r for r in
              db.execute("SELECT * FROM chunks WHERE channel='atlas'")}
    for name, book in data["sources"].items():
        src = db.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
        if not src or src["sha"] != book["sha"]:
            raise ValueError("different source edition: " + name)
        for note in book.get("entries", ()):
            if not note.get("key"):  # A new annotation need not be linked yet.
                continue
            key = note["key"]
            unit = "lines" if src["kind"] == "fiction" else "pages"
            if (unit not in note or key in entries or not note["concepts"]
                    or set(note["concepts"]) - concepts.keys()
                    or note["evidence"] not in ("read", "checked")):
                raise ValueError("invalid graph entry: " + key)
            row = chunks.get((name, *atlas.bounds(src["text"], note)))
            if not row or (row["heading"], row["note"]) != (note["title"], note["note"]):
                raise ValueError("stale annotation: " + key)
            entries[key] = {**note, "id": row["id"], "source": name, "kind": src["kind"]}
    for link in links:
        ends = (link["left"], link["right"])
        if (link["relation"] not in RELATIONS or not link["reason"].strip()
                or entries[link["study"]]["kind"] != "science"):
            raise ValueError("missing basis for comparison")
        for lens, key in zip(ends, link["examples"], strict=True):
            if lens not in entries[key]["concepts"] or entries[key]["kind"] != "fiction":
                raise ValueError(f"unbound comparison: {key}/{lens}")
    return concepts, entries, links


def _fingerprint(db, model):
    # Partial channels, rebuilt chunks, changed model or changed vector => no old suggestions.
    h = hashlib.sha256(model.encode())
    for r in db.execute("""SELECT c.id,s.kind,v.vec FROM chunks c JOIN sources s ON s.name=c.source
                           LEFT JOIN vectors v ON c.id=v.id AND v.model=? ORDER BY c.id""", (model,)):
        if r[2] is None:
            return None
        h.update(r[0].encode())
        h.update(r[1].encode())
        h.update(r[2])
    return h.hexdigest()


def _edge_digest(db):
    digest = hashlib.sha256()
    for row in db.execute("SELECT passage,anchor,cosine FROM literary_neighbors ORDER BY passage,anchor"):
        digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def link(db, model, path=DEFAULT):
    """Refresh a reproducible projection from real, complete channels in one transaction."""
    import numpy as np
    concepts, entries, links = catalog(db, path)
    stamp = _fingerprint(db, model)
    if not stamp:
        raise ValueError("finish embed before linking")
    edges = []
    for kind in ("fiction", "science"):
        groups = {}
        for channel in ("atlas", "text"):
            rows = db.execute("""SELECT c.id,v.vec FROM chunks c JOIN sources s ON s.name=c.source
                JOIN vectors v ON c.id=v.id WHERE s.kind=? AND c.channel=? AND v.model=?
                ORDER BY c.id""", (kind, channel, model)).fetchall()
            if not rows:
                break
            ids, raw = zip(*rows)
            if len(set(map(len, raw))) != 1 or len(raw[0]) % 4:
                raise ValueError("inconsistent vector dimensions")
            matrix = np.frombuffer(b"".join(raw), dtype="<f4").reshape(len(ids), -1)
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            if not np.isfinite(norms).all() or not (norms > 0).all():
                raise ValueError("invalid vector")
            groups[channel] = (ids, matrix / norms)
        if len(groups) != 2:
            continue
        anchors, notes = groups["atlas"]
        passages, texts = groups["text"]
        for start in range(0, len(texts), 512):
            similarity = texts[start:start+512] @ notes.T
            for i, scores in enumerate(similarity):
                for j in np.argsort(-scores, kind="stable")[:2]:
                    edges.append((passages[start+i], anchors[j], float(scores[j])))
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS literary_neighbors(
                   passage TEXT,anchor TEXT,cosine REAL,PRIMARY KEY(passage,anchor)) WITHOUT ROWID""")
        db.execute("DELETE FROM literary_neighbors")
        db.executemany("INSERT INTO literary_neighbors VALUES (?,?,?)", edges)
        db.execute("CREATE INDEX IF NOT EXISTS lit_anchor ON literary_neighbors(anchor,cosine)")
        if stamp != _fingerprint(db, model):
            raise ValueError("index changed while linking")
        digest = _edge_digest(db)
        db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (STAMP, stamp+":"+digest))
    return {"concepts": len(concepts), "comparisons": len(links), "anchors": len(entries),
            "evidence": dict(Counter(x["evidence"] for x in entries.values())),
            "concept_links": sum(len(e["concepts"]) for e in entries.values()),
            "passages": len({e[0] for e in edges}), "proposed": len(edges), "model": model,
            "vectors_digest": stamp, "edge_digest": digest}


def _terms(text):
    return {stem(w) for w in re.findall(r"[^\W_]+", atlas.normalize(text))
            if len(w) > 2 and w not in atlas.STOP}


def _projection(db, model):
    row = db.execute("SELECT value FROM meta WHERE key=?", (STAMP,)).fetchone()
    if not model or not row:
        return "absent"
    stamp = _fingerprint(db, model)
    if not stamp or stamp+":"+_edge_digest(db) != row[0]:
        return "stale"
    return "available"


def _suggestions(db, anchors, raw, limit):
    # Explore beyond annotated ranges. Near neighbours can still be irrelevant.
    candidates = {}
    for key, entry in anchors.items():
        rows = db.execute("""SELECT n.passage,n.cosine FROM literary_neighbors n
            JOIN chunks p ON p.id=n.passage
            WHERE n.anchor=? AND NOT EXISTS (SELECT 1 FROM chunks a
              WHERE a.source=p.source AND a.channel='atlas' AND p.end>a.start AND p.start<a.end)
            ORDER BY n.cosine DESC,n.passage LIMIT 12""", (entry["id"],))
        for ident, score in rows:
            priority = 1/(8+raw[ident]) if ident in raw else 0
            if ident not in candidates or score+priority > candidates[ident][0]:
                candidates[ident] = (score+priority, key, score)
    result = []
    for ident, (_, key, score) in sorted(candidates.items(), key=lambda p: (-p[1][0], p[0])):
        passage = atlas.read(db, ident, 0)
        if any(x["source"] == passage["source"] and abs(x["start"]-passage["start"]) < 1800
               for x in result):
            continue
        result.append({k: passage[k] for k in ("id", "source", "start", "line_start", "line_end")} |
                      {"via": key, "anchor_id": anchors[key]["id"], "cosine": round(score, 6),
                       "evidence": "proposed", "raw_rank": raw.get(ident)})
        if len(result) >= limit:
            break
    return result


def explore(db, query, enc=None, model=None, *, path=DEFAULT, lenses=(), via=None,
            limit=4, scope=None, context=0, packet=None, passage=None):
    """An author supplies the question. No inference of mood or plot from the player."""
    if not query.strip() or not 1 <= limit <= 20 or via and via not in RELATIONS:
        raise ValueError("invalid reading request")
    concepts, entries, links = catalog(db, path)
    if set(lenses) - concepts.keys():
        raise ValueError("unknown concept")
    coverage = atlas.semantic_coverage(db, "fiction", model)
    used = sorted(k for k, v in coverage.items() if enc is not None and model and
                  v["total"] == v["ready"] and v["ready"] and _terms(query))
    state = _projection(db, model)
    # Preserve the ordinary retrieval list, including unannotated texts.
    direct = atlas.search(db, query, "fiction", max(12, limit), enc, model)
    originals = atlas.search(db, query, "fiction", limit, enc, model, channel="text")
    raw = {x["id"]: i for i, x in enumerate(originals, 1)}
    if passage:
        seed = atlas.read(db, passage, 0)
        if seed["kind"] != "fiction" or seed["channel"] != "text":
            raise ValueError("use a fiction passage")
        raw[passage] = 0
    ranks = {x["id"]: i for i, x in enumerate(direct, 1)}
    words = _terms(query)
    matches = {k: sorted(words & _terms(v["terms"]+" "+v["label"])) for k, v in concepts.items()}
    weights = Counter({k: len(v) for k, v in matches.items()})
    for e in entries.values():
        if e["id"] in ranks:
            for k in e["concepts"]:
                weights[k] += 1 / (1 + ranks[e["id"]])
    for lens in lenses:
        weights[lens] += 10
    incoming = []
    if state == "available":
        by_id = {v["id"]: k for k, v in entries.items() if v["kind"] == "fiction"}
        for ident, rank in sorted(raw.items(), key=lambda p: p[1]):
            for anchor, cosine in db.execute("""SELECT anchor,cosine FROM literary_neighbors
                    WHERE passage=? ORDER BY cosine DESC,anchor""", (ident,)):
                if anchor not in by_id:
                    continue
                key = by_id[anchor]
                incoming.append({"id": ident, "via": key, "anchor_id": anchor,
                                 "cosine": round(cosine, 6), "evidence": "proposed"})
                for k in entries[key]["concepts"]:
                    weights[k] += (2 if rank == 0 else .15 / rank) * max(0, cosine)
    seeds = set(lenses or [k for k, w in weights.most_common(4) if w > 0])
    candidates = []
    for edge in links:
        if via and edge["relation"] != via:
            continue
        for direction in (0, 1):
            x, y = (edge["left"], edge["right"])
            first, second = edge["examples"]
            if direction:
                x, y = y, x
                first, second = second, first
            if x not in seeds:
                continue
            score = weights[x] + .55*weights[y] + sum(1 / (1+ranks[entries[v]["id"]])
                         for v in (first, second) if entries[v]["id"] in ranks)
            candidates.append((score, x, y, first, second, edge))
    paths, seen, selected = [], set(), {}
    # Diversify by the second method, never by author. Raw ranks remain accessible.
    for score, x, y, first, second, edge in sorted(candidates, key=lambda x: -x[0]):
        if frozenset((first, second)) in seen or second in selected:
            continue
        seen.add(frozenset((first, second)))
        selected.update({k: entries[k] for k in (first, second)})
        paths.append({"from": x, "to": y, "relation": edge["relation"],
                      "examples": [first, second], "study": edge["study"],
                      "reason": edge["reason"], "evidence": "editorial_comparison",
                      "via": {"requested": x in lenses, "terms": matches[x],
                              "direct_ranks": [ranks.get(entries[k]["id"]) for k in (first, second)]}})
        if len(paths) >= limit:
            break
    suggestions = _suggestions(db, selected, raw, limit) if state == "available" else []
    studies = {p["study"]: entries[p["study"]] for p in paths}
    output = {"mode": "hybrid" if len(used)==2 else "hybrid-limited" if used else "lexical",
              "semantic_channels": used, "coverage": coverage, "direct": direct[:limit],
              "paths": paths, "concepts": {k: v["label"] for k, v in concepts.items()
                          if any(k in (p["from"], p["to"]) for p in paths)},
              "examples": selected, "studies": studies, "neighbors": state,
              "originals": originals, "similar_notes": incoming, "proposals": suggestions}
    if scope:
        output["active"] = atlas.active(db, scope, context)
    if packet is not None:
        from .writer_context import reading_sources
        output["memory_sources"] = reading_sources(packet)
    return output


def arguments(sub):
    sub.add_parser("link").add_argument("--atlas", type=Path, default=DEFAULT)
    p = sub.add_parser("explore")
    p.add_argument("--atlas", type=Path, default=DEFAULT)
    p.add_argument("query")
    p.add_argument("--lens", action="append", default=[])
    p.add_argument("--via", choices=RELATIONS)
    p.add_argument("--limit", type=int, default=4)
    p.add_argument("--scope")
    p.add_argument("--passage")
    p.add_argument("--context", type=int, default=0)
    p.add_argument("--next", type=Path)


def command(db, args):
    from . import meaning
    if args.command == "link":
        return link(db, meaning.MODEL_ID, args.atlas)
    packet = json.loads(args.next.read_text(encoding="utf-8")) if args.next else None
    return explore(db, args.query, meaning.encoder(), meaning.MODEL_ID, path=args.atlas,
                   lenses=args.lens, via=args.via, limit=args.limit, scope=args.scope,
                   context=args.context, packet=packet, passage=args.passage)

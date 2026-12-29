"""Situational access to author experience, not a judge of literary attention."""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
from collections import Counter
from pathlib import Path

from . import author_direction as direction
from . import author_experience as experience
from . import heuristic_history, meaning

TURN = re.compile(r"s(\d+)\.text\.(\d+)\Z")
SOURCE = re.compile(r"archive/turns/s(\d+)/(s\d+\.text\.\d+)\.md\Z")


def _ordinal(value):
    match = TURN.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else None


def _source_turn(source):
    m = SOURCE.fullmatch(source["path"])
    if m is None:
        return None
    turn = m.group(2)
    return turn if int(m.group(1)) == _ordinal(turn)[0] else None


def _terms(text):
    return {heuristic_history.stem(w) for w in heuristic_history.tokens(text)}


def _documents(memory, cursor):
    """Only scene-grounded current readings in the writer's temporal scope."""
    ceiling = _ordinal(cursor)
    if ceiling is None:
        raise ValueError("valid cursor required")
    result = {}
    for note in experience.validate(memory)["notes"]:
        latest = note["revisions"][-1]
        if latest["status"] != "working":
            continue
        sources = note["sources"] + latest["sources"]
        turns = [_source_turn(s) for s in sources]
        # Research and mixed-scope notes remain accessible by ID, but are
        # deliberately not injected as literary associations.
        if not turns or any(t is None or _ordinal(t) > ceiling for t in turns):
            continue
        text = "\n".join((note["title"], note["observation"], latest["meaning"]))
        result[note["id"]] = (note, turns, text)
    return result


def _view(note, reasons):
    return {"id": note["id"], "title": note["title"],
            "observation": note["observation"], "sources": note["sources"],
            "revision": len(note["revisions"]), "current": note["revisions"][-1],
            "reasons": reasons}


def _cosine(left, right):
    if len(left) != len(right) or not left:
        raise ValueError("embedding dimensions")
    if not all(math.isfinite(x) for x in (*left, *right)):
        raise ValueError("invalid embedding")
    a = math.sqrt(sum(x * x for x in left))
    b = math.sqrt(sum(x * x for x in right))
    return sum(x * y for x, y in zip(left, right)) / (a * b) if a and b else 0.0


def search(memory, aims, query, *, cursor, anchors=(), limit=3, enc=None):
    """Focus and separate one-hop periphery. No candidate becomes an instruction.

    An anchor must be an accepted source address supplied by the caller.
    Text matches and optional E5 are retrieval evidence, not truth.
    """
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid retrieval limit")
    if not isinstance(query, str):
        raise ValueError("query must be text")
    docs = _documents(memory, cursor)
    active = direction.current(aims, memory, scope="writing")
    interests = {}
    for row in active:
        if row["state"] in ("interest", "chosen"):
            for link in row["experience"]:
                interests.setdefault(link["id"], []).append(row["id"])
    anchors = {t for t in anchors if _ordinal(t) is not None
               and _ordinal(t) <= _ordinal(cursor)}
    qterms = _terms(query)
    doc_terms = {i: _terms(v[2]) for i, v in docs.items()}
    freq = Counter(w for terms in doc_terms.values() for w in terms)
    reasons, lexical, semantic = {}, {}, {}
    for ident, (note, turns, _) in docs.items():
        why = []
        matched = sorted(anchors.intersection(turns))
        if matched:
            why.append({"channel": "source", "turns": matched})
        hits = qterms & doc_terms[ident]
        # Two distinct lexical anchors avoid promotion by one generic word.
        # This is a conservative search heuristic, not a measure of salience.
        if len(hits) >= 2:
            lexical[ident] = sum(1 + math.log((len(docs)+1)/(freq[w]+1)) for w in hits)
            why.append({"channel": "lexical", "terms": sorted(hits)})
        if why:
            reasons[ident] = why
    semantic_status = "not_requested"
    if enc is not None:
        semantic_status = "no_query_or_candidates"
        if query.strip() and docs:
            try:
                # The existing local E5 encoder; no download or persistent
                # index. Use its standard query/passage prefixes and chunks.
                texts = [meaning.QUERY + query]
                owners = []
                for ident, (_, _, body) in docs.items():
                    for part in meaning.pieces(body):
                        owners.append(ident)
                        texts.append(meaning.PASSAGE + part)
                vectors = [list(v) for v in enc(texts)]
                if len(vectors) != len(texts):
                    raise ValueError("embedding count")
                for ident, vector in zip(owners, vectors[1:]):
                    score = _cosine(vectors[0], vector)
                    semantic[ident] = max(score, semantic.get(ident, -1.0))
                # Threshold is a tunable retrieval cutoff, not emotional
                # significance. It has not been calibrated for author prose.
                for ident, score in semantic.items():
                    if score >= .80:
                        reasons.setdefault(ident, []).append(
                            {"channel": "semantic_candidate", "cosine": round(score, 4)})
                semantic_status = "available"
            except (OSError, ValueError, TypeError, RuntimeError, ImportError, OverflowError):
                semantic = {}
                semantic_status = "unavailable"
    # Exact sources are first. Independent rank fusion among remaining
    # candidates; motives can break ties, never create a candidate alone.
    scores = Counter()
    for channel in (lexical, {i:s for i,s in semantic.items() if s >= .80}):
        for rank, ident in enumerate(sorted(channel, key=lambda x: (-channel[x], x)), 1):
            scores[ident] += 1 / (20 + rank)
    ordered = sorted(reasons, key=lambda i: (
        not any(r["channel"] == "source" for r in reasons[i]),
        -scores[i], not bool(interests.get(i)), i))
    selected = ordered[:limit]
    focus = []
    for ident in selected:
        why = list(reasons[ident])
        if ident in interests:
            why.append({"channel": "current_direction", "ids": interests[ident]})
        focus.append(_view(docs[ident][0], why))
    # One-hop current links are peripheral, not transitive proof.
    peripheral = []
    seen = set(selected)
    for ident in selected:
        note = docs[ident][0]
        linked = set(note["revisions"][-1]["related"])
        linked.update(i for i, (n, _, _) in docs.items()
                      if ident in n["revisions"][-1]["related"])
        for other in sorted(linked):
            if other in docs and other not in seen:
                peripheral.append(_view(docs[other][0],
                                        [{"channel": "association", "via": ident}]))
                seen.add(other)
                if len(peripheral) >= 2:
                    break
        if len(peripheral) >= 2:
            break
    return copy.deepcopy({"focus": focus, "peripheral": peripheral,
                          "semantic": semantic_status})


def for_scene(root, *, cursor, scene, player, people):
    """Small optional author-only context on the existing local writer route.

    Automatic route uses lexical and source channels. No encoder startup,
    model download, or memory mutation on a game turn.
    """
    try:
        path = Path(root) / direction.RELATIVE_PATH
        memory = experience.load(path.with_name("EXPERIENCE.json"))
        aims = direction.load(path, memory=memory)
        previous = scene.get("preceding_scene") or {}
        same = previous.get("relation") == "same_scene"
        anchors = [previous.get("turn")] if same else []
        # Don't carry an unrelated former location's prose into a new scene.
        names = [str(p.get("name") or "") for p in people.values()
                 if isinstance(p, dict)]
        query = "\n".join([str(scene.get("place") or ""), str(scene.get("setting") or ""),
                           str(player or ""), *names,
                           str(previous.get("text") or "")[-1800:] if same else ""])
        result = search(memory, aims, query, cursor=cursor, anchors=anchors)
        if not result["focus"]:
            return None
        return {"notice": "Авторские ассоциации, не канон, не знания NPC и не указание повторять сцену. "
                          "Свободно принять, переосмыслить или оставить их.",
                **result}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--cursor", required=True, help="accepted game cursor")
    parser.add_argument("--anchor", action="append", default=[], help="accepted source turn")
    parser.add_argument("--root", type=Path, default=experience.PATH.parents[3])
    parser.add_argument("--semantic", action="store_true", help="use installed local E5 if available")
    parser.add_argument("--limit", type=int, default=3)
    args = parser.parse_args()
    path = args.root / direction.RELATIVE_PATH
    memory = experience.load(path.with_name("EXPERIENCE.json"))
    aims = direction.load(path, memory=memory)
    enc = meaning.encoder() if args.semantic else None
    result = search(memory, aims, args.query, cursor=args.cursor, anchors=args.anchor,
                    limit=args.limit, enc=enc)
    if args.semantic and enc is None:
        result["semantic"] = "unavailable"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

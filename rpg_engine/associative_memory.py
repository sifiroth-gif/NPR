"""One source-addressable retrieval adapter, not a second memory authority.

Reuse the writer's exact archive, lexical shortlist and existing optional
heuristic/E5 channels. All outputs are accepted primary scenes. Associations
are navigation, not causal claims or proof of a character's knowledge.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path

from . import agent_memory, hot, history_access, heuristic_history
from .agent_api import sha_text
from .episode import ID

WIDE = re.compile(r"истори[яию]|отношени|взаимоотношени|с самого начала|развивал|\bменял(?:ся|ась|ось|ись)\b|(?:как|когда|что|где|зачем|кто)\s+(?:\w+\s+){0,3}менял[аи]?\b|последстви|несколько сесси|раньше и|до и после|хронологи|обещани|вспомни.*прошл", re.I)
NEAR = re.compile(r"контекст|предшеств|что было (?:до|после)|соседн|эпизод целиком", re.I)
SESSION = re.compile(r"(?:сесси[яиюе]|session)\s*(\d{1,3})(?!\d)", re.I)
DATE = re.compile(r"\b\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d)?\b")
POOL = 32


def words(value):
    return set(heuristic_history.tokens(value))


def text(row):
    return " ".join(str(row.get(k) or "") for k in ("player", "gm", "line", "place"))


def request_scope(query):
    # Only explicit internal date and explicit session identifiers are filters.
    # No guessing of relative dates across the novel's several calendars.
    sessions = {int(x) for x in SESSION.findall(query)}
    dates = DATE.findall(query)
    return sessions, dates[0] if len(dates) == 1 else None


def source_record(memory, ident):
    if not isinstance(ident, str) or not ID.fullmatch(ident):
        return None
    if hot.turn_number(ident) > hot.turn_number(memory.ctx.nxt["cursor"]):
        return None
    row = memory.ctx.episode.record(ident) or {}
    if row.get("kind") in ("ooc", "technical", "void") or history_access.is_retracted(row, memory.versions):
        return None
    return row or None


def _matches_scope(row, ident, sessions, date):
    return (not sessions or hot.turn_number(ident)[0] in sessions) and (
        date is None or str(row.get("at") or "").startswith(date))


def _ranked(scores):
    return sorted(scores, key=lambda x: (scores[x], hot.turn_number(x)), reverse=True)


def _advanced(memory, query, sessions, date, actor_refs=()):
    """Reuse the existing whole-history index only when the checkout has it.

    No model download, no remote inference. Index hits are candidates only;
    unresolvable legacy fragments never become invented scene IDs.
    """
    from . import meaning
    state = Path(memory.state)
    manifest = state / "archive/heuristic-recall/manifest.json"
    if not manifest.is_file():
        return {}, {}, {}
    try:
        index = getattr(memory, "_associative_index", None)
        if index is None:
            index = heuristic_history.load(manifest)
            memory._associative_index = index
        eligible = {row["id"]: row for row in index["records"]
                    if ID.fullmatch(str(row.get("id", ""))) and row.get("kind") == "played"
                    and hot.turn_number(row["id"]) <= hot.turn_number(memory.ctx.nxt["cursor"])
                    and _matches_scope(row, row["id"], sessions, date)}
        # The source records may be read from a newer authoritative journal.
        # Rank only; never use the index's old preview as source prose.
        scoped = {**index, "records": list(eligible.values())}
        lexical = heuristic_history.query(scoped, query, limit=30)["matches"]
        lex = {hit["id"]: float(hit["coverage"]) for hit in lexical}
        # Only use a local installed encoder and existing vectors. No startup
        # on the regular sparse-checkout play path.
        semantic, actor_semantic = {}, {}
        if (state / meaning.FOLDER / "meta.json").is_file():
            enc = meaning.encoder()
            if enc is not None:
                hits = meaning.search(state, query, enc=enc, limit=POOL,
                                      allow=lambda rid: rid in eligible)
                semantic = {ident: float(score) for ident, score in (hits or [])}
                if actor_refs:
                    hits = meaning.search(state, query, enc=enc, limit=POOL,
                                          allow=lambda rid: rid in eligible and rid in actor_refs)
                    actor_semantic = {ident: float(score) for ident, score in (hits or [])}
        return lex, semantic, actor_semantic
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError):
        return {}, {}, {}


def ranked(memory, query, lexical, *, actors=()):
    sessions, date = request_scope(query)
    terms = words(query)
    initial = _ranked(lexical)
    if sessions or date:
        initial = [i for i in initial if (r := source_record(memory, i)) and
                   _matches_scope(r, i, sessions, date)]
    baseline = initial[:POOL]
    from . import voice_memory
    actor_refs = voice_memory.links(memory, actors)
    extra, semantic, actor_semantic = _advanced(memory, query, sessions, date, actor_refs)
    actor_lex = [i for i in initial if i in actor_refs][:POOL]
    pool = list(dict.fromkeys([*baseline, *extra, *semantic, *actor_semantic, *actor_lex]))
    rows = {}
    for ident in pool:
        row = source_record(memory, ident)
        if row and _matches_scope(row, ident, sessions, date):
            rows[ident] = row
    if not rows:
        return [], {}
    # Independent candidate union + reciprocal rank fusion. The lexical
    # channel remains strong, exact words improve Russian-name precision.
    freq = defaultdict(int)
    doc_terms = {}
    for ident, row in rows.items():
        doc_terms[ident] = words(text(row))
        for term in terms & doc_terms[ident]:
            freq[term] += 1
    exact = {ident: sum(1 + math.log((len(rows)+1)/(freq[w]+1))
                       for w in terms & tokens) for ident, tokens in doc_terms.items()}
    scores = defaultdict(float)
    channels = defaultdict(list)
    def add(ids, label, weight):
        for rank, ident in enumerate(ids, 1):
            if ident in rows:
                scores[ident] += weight / (20 + rank)
                channels[ident].append(label)
    add(baseline, "lexical", 1.8)
    add([i for i in _ranked(exact) if exact[i] > 0], "exact_words", .8)
    add(list(extra), "heuristic", .65)
    add(list(semantic), "semantic", 1.15)
    add(list(actor_semantic), "actor_semantic", 2.0)
    add(actor_lex, "actor_source", 1.0)
    # An actor request is a navigation hint. A name occurrence is explicitly
    # NOT witness evidence. Do not rank all family history for routine queries.
    world = getattr(memory.ctx, "world", {})
    cast = world.get("cast") or {}
    names = {w for actor in actors if actor != "shiki"
             for w in words((cast.get(actor) or {}).get("name") or "")}
    if names:
        add([i for i in _ranked({i: len(names & v) for i,v in doc_terms.items()})
             if names & doc_terms[i]], "actor_mention_only", .25)
    ordered = sorted(scores, key=lambda i: (scores[i], hot.turn_number(i)), reverse=True)
    return ordered, dict(channels)


def _verified_links(memory, seeds, *, actors=(), query=""):
    """Read the existing source-bound memory projection, not its assertions.

    Both endpoints and all stored source hashes must match. Only IDs and
    relation type leave this function; private beliefs and holders are not
    exposed. A source linkage is not evidence that someone witnessed it.
    """
    try:
        candidates = agent_memory.candidates(memory.state, set(actors), set(seeds),
            getattr(memory.ctx.episode, "local", {}), cursor=memory.ctx.nxt["cursor"], limit=None)
        relevant = [row for row in candidates if set(row.get("sources") or []) & set(seeds)]
        def resolve(ident):
            row = source_record(memory, ident)
            if row:
                gm = row.get("gm")
                if isinstance(gm, str) and gm:
                    return sha_text(gm), row
            return None
        verified, _ = agent_memory.verified_candidates(relevant, resolve, limit=12)
        out = {}
        for row in verified:
            for ident in row["sources"]:
                if ident not in seeds:
                    out.setdefault(ident, "verified_shared_source")
        return out
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def select(memory, query, lexical, explicit, actors=()):
    """Return additional source IDs plus transparent retrieval reasons."""
    from .voice_memory import VOICE_QUERY
    wide = bool(WIDE.search(query) or VOICE_QUERY.search(query))
    near = bool(NEAR.search(query))
    limit = max(len(explicit), 8 if wide else 5 if near else 3)
    # Exact explicit requests retain priority; the search may add context.
    ordered, channels = ranked(memory, query, lexical, actors=actors)
    selected = list(explicit)
    seeds = list(dict.fromkeys([*explicit, *ordered[:2]]))
    reasons = {i: ["explicit"] for i in explicit}
    sessions, date = request_scope(query)
    def add(ident, why):
        if len(selected) >= limit or ident in selected:
            return
        row = source_record(memory, ident)
        if row is not None and _matches_scope(row, ident, sessions, date) and memory.scene(ident) is not None:
            selected.append(ident)
            reasons[ident] = why
    if wide or near:
        # Keep relevant anchors, then genuine linked evidence and same-place
        # adjacent turns. No synthetic causal link; never cross cursor.
        for ident in ordered[:2]:
            add(ident, channels.get(ident, []))
        for ident, why in _verified_links(memory, seeds, actors=actors, query=query).items():
            add(ident, [why])
        if near:
            for anchor in seeds:
                session, number = hot.turn_number(anchor)
                origin = source_record(memory, anchor) or {}
                for offset in (-1, 1):
                    if number + offset < 1:
                        continue
                    ident = f"{anchor.split('.')[0]}.text.{number+offset:03d}"
                    row = source_record(memory, ident)
                    if row and origin.get("place") and row.get("place") == origin["place"]:
                        add(ident, ["adjacent_same_place"])
        if wide:
            covered = {hot.turn_number(i)[0] for i in selected}
            for ident in ordered:
                session = hot.turn_number(ident)[0]
                if session not in covered:
                    add(ident, channels.get(ident, []) + ["cross_session"])
                    covered.add(session)
    for ident in ordered:
        add(ident, channels.get(ident, []))
    return selected, reasons, limit

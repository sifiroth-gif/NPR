"""Source-bound interpretations. The journal and HOT remain authoritative."""
from __future__ import annotations

import json
from pathlib import Path

from .agent_api import MEMORY_KINDS, MEMORY_STATES, dumps, require, sha_text
from .episode import ACTOR, ID

DIRECTORY = "archive/agent-memory"
KINDS = set(MEMORY_KINDS)
STATES = set(MEMORY_STATES)
FIELDS = {"kind", "status", "text", "actors", "holder", "sources"}


def rulings():
    path = Path(__file__).resolve().parents[1] / "campaigns/shiki/continuity/PLAYER_CORRECTIONS.json"
    return json.loads(path.read_text(encoding="utf-8"))


def superseded():
    return {(r["turn"], r["scene_sha256"], r["fact_sha256"])
            for item in rulings() for r in item.get("supersedes", [])}


def excluded(layer, fact, rulings):
    """Match only the disavowed reading of this exact primary revision."""
    from .history_access import turn_digest
    ident = layer.get("turn")
    return (ident, layer.get("hashes", {}).get(ident), turn_digest(fact)) in rulings


def reviewed(rows, decisions):
    """The technical reviewer can discard or clarify a candidate, keeping its provenance."""
    require(isinstance(decisions, list), "Invalid memory review")
    reviewed_rows = list(rows)
    checked = set()
    for decision in decisions:
        require(isinstance(decision, dict) and type(decision.get("index")) is int,
                "Missing candidate index")
        index = decision["index"]
        require(0 <= index < len(rows) and index not in checked, "Invalid memory candidate index")
        checked.add(index)
        verdict = decision.get("decision")
        if verdict == "omit":
            reviewed_rows[index] = None
        else:
            require(verdict == "clarify", "Unknown memory decision")
            reviewed_rows[index] = {**rows[index], **{key: decision[key] for key in ("kind", "status", "text")}}
    return [row for row in reviewed_rows if row is not None]


def validate_rows(rows, allowed):
    require(isinstance(rows, list) and len(rows) <= 48, "Invalid semantic memory list")
    result = []
    for row in rows:
        require(isinstance(row, dict) and set(row) == FIELDS, "Invalid semantic memory fields")
        require(row["kind"] in KINDS and row["status"] in STATES, "Invalid memory modality")
        require(isinstance(row["text"], str) and 0 < len(row["text"].strip()) <= 1800, "Empty memory")
        actors, holder, refs = row["actors"], row["holder"], row["sources"]
        require(isinstance(actors, list) and len(actors) <= 16
                and all(isinstance(a, str) and ACTOR.fullmatch(a) for a in actors), "Invalid memory actors")
        require(holder is None or isinstance(holder, str) and ACTOR.fullmatch(holder),
                "Memory holder must be a character ID")
        require(row["kind"] != "belief" or holder is not None or row["status"] == "uncertain",
                "A confirmed belief requires its holder")
        require(isinstance(refs, list) and 1 <= len(refs) <= 12
                and all(isinstance(ref, str) and ref in allowed for ref in refs), "Unverified memory source")
        # A stated holder is also a participant, even when the provider left it out of actors.
        cast = actors if holder is None else [*actors, holder]
        result.append({**row, "actors": list(dict.fromkeys(cast)), "sources": list(dict.fromkeys(refs))})
    return result


def grounded_recall(row, sources):
    """Use accepted prose or an archived OOC correction, never a pending input."""
    fact = {k: v for k, v in row.items() if k != "evidence"}
    normalized, = validate_rows([fact], sources)
    if normalized["kind"] == "contradiction":
        require(len(normalized["sources"]) >= 2, "A contradiction needs both source IDs")
    anchor = row["evidence"]
    source, quote = anchor["source"], anchor["quote"]
    require(source in normalized["sources"], "Unrelated source")
    record = sources[source]
    field = "player" if record.get("kind") == "ooc" else "gm"
    require(isinstance(quote, str) and quote.strip() and quote in (record.get(field) or ""),
            "No verbatim evidence in the cited turn")
    roles = {k: anchor[k] for k in ("subject", "recipient") if anchor.get(k)}
    require(all(isinstance(actor, str) and actor in normalized["actors"] for actor in roles.values()),
            "Unknown participant in evidence")
    return {**normalized, "evidence": {"source": source, "at": record.get("at"),
                                      "quote": quote, **roles}}


def pack(turn, rows, resolved):
    """Use the accepted prose hash, even for an amendment to the same turn ID."""
    ident = turn["id"]
    refs = {**resolved, ident: sha_text(turn["gm"])}
    accepted = validate_rows(rows, refs)
    require(all(ident in row["sources"] for row in accepted), "No primary evidence from this scene")
    hashes = {source: refs[source] for row in accepted for source in row["sources"]}
    return {"schema": "npr-agent-memory/1", "hashes": hashes, "facts": accepted}


def verify(turn):
    layer = turn.get("agent_memory")
    if layer is None:
        return
    require(isinstance(layer, dict) and set(layer) == {"schema", "hashes", "facts"}
            and layer["schema"] == "npr-agent-memory/1", "Invalid memory projection")
    hashes = layer["hashes"]
    require(isinstance(hashes, dict) and all(
        ID.fullmatch(key) and isinstance(value, str) and len(value) == 64
        and all(c in "0123456789abcdef" for c in value) for key, value in hashes.items()),
        "Invalid memory reference")
    facts = validate_rows(layer["facts"], hashes)
    require(set(hashes) == {s for row in facts for s in row["sources"]}, "Unreferenced source")
    if facts:
        require(hashes.get(turn["id"]) == sha_text(turn["gm"])
                and all(turn["id"] in row["sources"] for row in facts), "Memory belongs to other prose")


def _same_projection(row, turn):
    """A plain replay can lack a projection without invalidating the existing one."""
    return (not turn.get("amend") and turn.get("agent_memory") is None
            and isinstance(turn.get("gm"), str)
            and row["hashes"].get(turn["id"]) == sha_text(turn["gm"]))


def record(state, session, turns):
    """Replace a projection by its turn ID, including amendments; never touch verbatim sources."""
    path = Path(state) / DIRECTORY / f"s{session:03}.jsonl"
    changes = {turn["id"]: turn for turn in turns}
    if not changes:
        return
    existing = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                row = json.loads(line)
                existing[row["turn"]] = row
    for ident, turn in changes.items():
        if ident in existing and _same_projection(existing[ident], turn):
            continue
        existing.pop(ident, None)
        layer = turn.get("agent_memory")
        if layer and layer["facts"]:
            existing[ident] = {"turn": ident, "at": turn["at"], **layer}
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(dumps(value) + "\n" for _, value in sorted(existing.items()))
    if existing or path.exists():
        path.write_text(data, encoding="utf-8")


def candidates(state, actors, source_ids, local, *, cursor, limit=24):
    """A later interpretation never overwrites an earlier one; both are evidence candidates."""
    from .hot import turn_number
    root = Path(state) / DIRECTORY
    ceiling = turn_number(cursor)
    records = {turn["id"]: {"turn": turn["id"], "at": turn["at"], **turn["agent_memory"]}
               for turn in local.values() if turn.get("agent_memory")}
    for path in sorted(root.glob("s[0-9][0-9][0-9].jsonl"), reverse=True):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line:
                row = json.loads(line)
                if row["turn"] not in local or _same_projection(row, local[row["turn"]]):
                    records.setdefault(row["turn"], row)
    relevant = []
    withdrawn = superseded()
    for key in sorted(records, key=turn_number, reverse=True):
        if turn_number(key) > ceiling:
            continue
        row = records[key]
        for fact in row["facts"]:
            if excluded(row, fact, withdrawn):
                continue
            if fact["kind"] == "contradiction" and len(set(fact["sources"])) < 2:
                continue
            if set(fact["sources"]) & source_ids or (set(fact["actors"]) - {"shiki"}) & actors or (
                    fact["status"] == "open" and not fact["actors"]):
                relevant.append({"turn": key, "at": row["at"], **fact, "hashes": row["hashes"]})
    relevant.sort(key=lambda row: not bool(set(row["sources"]) & source_ids))
    # Bound candidate count, preserve full original sources for every included interpretation.
    return relevant if limit is None else relevant[:limit]


def verified_candidates(rows, resolve, *, limit=24):
    """Check primary hashes before the selection quota; retain exact evidence."""
    selected, sources, cache, seen = [], {}, {}, set()
    for row in rows:
        try:
            refs = row["sources"]
            if not refs or row["turn"] not in refs:
                continue
            for ref in refs:
                if ref not in cache:
                    cache[ref] = resolve(ref)
            if not all(cache[ref] and cache[ref][0] == row["hashes"].get(ref) for ref in refs):
                continue
            signature = dumps([row["kind"], row["status"], row["text"], sorted(set(row["actors"])),
                               row["holder"], sorted((ref, row["hashes"][ref]) for ref in set(refs))])
        except (KeyError, TypeError, ValueError):
            continue
        if signature in seen:
            continue
        seen.add(signature)
        selected.append(row)
        sources.update({ref: cache[ref][1] for ref in refs})
        if len(selected) >= limit:
            break
    return selected, sources

"""Derived intersession review; no model calls or changes to primary history."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from . import agent_memory, history_access, hot
from .agent_api import dumps, sha_text
from .episode import ID


def primary(state):
    state = Path(state)
    versions = history_access.retracted_versions(state)
    records = {}
    for path in sorted((state / "archive").glob("session-*-turns.jsonl")):
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.strip():
                row = json.loads(raw)
                if ID.fullmatch(str(row.get("id", ""))):
                    records[row["id"]] = row
    path = state / "recovery/TURN.json"
    if path.is_file():
        row = json.loads(path.read_text(encoding="utf-8"))
        if ID.fullmatch(str(row.get("id", ""))):
            records[row["id"]] = row
    return {ident: row for ident, row in records.items()
            if not history_access.is_retracted(row, versions)}


def source_hash(row):
    if not row:
        return None
    value = row.get("gm")
    if row.get("kind") in ("ooc", "technical", "void"):
        value = value or row.get("player")
    return sha_text(value) if isinstance(value, str) and value else None


def build(state, session, *, author_core=None):
    state = Path(state)
    records = primary(state)
    hashes = {ident: source_hash(row) for ident, row in records.items()}
    deferred = sorted((ident for ident, row in records.items()
                       if hot.turn_number(ident)[0] == int(session)
                       and (row.get("memory_pending") or (row.get("review") or {}).get("memory_pending"))),
                      key=hot.turn_number)
    ceiling = (int(session), 10**9)
    grouped, unresolved = defaultdict(list), []
    total = 0
    withdrawn = agent_memory.superseded()
    for path in sorted((state / agent_memory.DIRECTORY).glob("s[0-9][0-9][0-9].jsonl")):
        for raw in path.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            layer = json.loads(raw)
            ident = layer.get("turn")
            if not ID.fullmatch(str(ident)) or hot.turn_number(ident) > ceiling:
                continue
            for index, fact in enumerate(layer.get("facts") or []):
                total += 1
                try:
                    if agent_memory.excluded(layer, fact, withdrawn):
                        unresolved.append({"turn": ident, "index": index,
                                           "reason": "corrected_reading"})
                        continue
                    valid = agent_memory.validate_rows([fact], layer["hashes"])[0]
                    refs = valid["sources"]
                    invalid = [ref for ref in refs if not hashes.get(ref) or hashes[ref] != layer["hashes"].get(ref)
                               or hot.turn_number(ref) > ceiling]
                    if ident not in refs or invalid:
                        unresolved.append({"turn": ident, "index": index,
                                           "reason": "missing_or_changed_source", "sources": invalid or refs})
                        continue
                    signature = dumps([valid["kind"], valid["status"], valid["text"],
                                       sorted(set(valid["actors"])), valid["holder"]])
                    grouped[signature].append({"turn": ident, "index": index, "sources": refs,
                                                "hashes": {ref: hashes[ref] for ref in refs}})
                except (KeyError, TypeError, ValueError, AttributeError):
                    unresolved.append({"turn": ident, "index": index, "reason": "malformed_projection"})
    clusters = [{"key": hashlib.sha256(key.encode()).hexdigest(),
                 "kind": json.loads(key)[0], "status": json.loads(key)[1],
                 "holder": json.loads(key)[4], "evidence": values}
                for key, values in sorted(grouped.items()) if len(values) > 1]
    corrections = []
    ledger = state / "recovery/RETRACTED_TURNS.json"
    if ledger.is_file():
        for line in json.loads(ledger.read_text(encoding="utf-8")).get("decision", "").splitlines():
            refs = [ref for ref in dict.fromkeys(ID.findall(line)) if hot.turn_number(ref) <= ceiling]
            if refs:
                corrections.append({"source": "retraction_ledger", "turns": refs, "text": line})
    for item in agent_memory.rulings():
        if hot.turn_number(item.get("effective_from", item["source_turns"][-1])) <= ceiling:
            corrections.append({"source": "PLAYER_CORRECTIONS.json",
                                "turns": item["source_turns"], "text": item["correction"]})
    if author_core:
        for line in Path(author_core).read_text(encoding="utf-8").splitlines():
            if "поправк" not in line.lower():
                continue
            refs = [ref for ref in dict.fromkeys(ID.findall(line)) if hot.turn_number(ref) <= ceiling]
            if refs:
                corrections.append({"source": "GM_CORE.md", "turns": refs, "text": line})
    return {"schema": "npr-dream-review/1", "session": session, "projections": total,
            "memory_pending": deferred,
            "source_verified": total - len(unresolved), "unique_readings": len(grouped),
            "equivalent_readings": clusters, "unresolved": unresolved, "author_review": corrections,
            "rule": "Only source integrity and exact equivalence checked. No semantic verdict, new canon, automatic literary rule or deletion."}


def save(state, session):
    root = Path(state)
    core = Path(__file__).resolve().parents[1] / "campaigns/shiki/GM_CORE.md"
    result = build(root, session, author_core=core if core.is_file() else None)
    path = root / "archive" / f"session-{session:03d}-intelligence.GM_ONLY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"path": str(path.relative_to(root)), "verified": result["source_verified"],
            "unresolved": len(result["unresolved"]), "equivalent_groups": len(result["equivalent_readings"]),
            "author_review": len(result["author_review"]), "memory_pending": len(result["memory_pending"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("session", type=int)
    args = parser.parse_args()
    print(dumps(save(args.state, args.session)))


if __name__ == "__main__":
    main()

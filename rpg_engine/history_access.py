"""Source-scoped historical access. A mention is not presence or knowledge."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import identity, presence

WITNESS = frozenset(("present", "witness", "witnessed"))
PLAYED = re.compile(r"s\d+\.text\.\d+")
REMOTE = re.compile(r"по рации|по связи|за кадром|в другом месте|издалека|голос в записи", re.I)


def turn_digest(turn):
    """Identity of a submitted turn, independent of JSON formatting."""
    encoded = json.dumps(turn, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def retracted_versions(state_dir):
    path = Path(state_dir) / "recovery/RETRACTED_TURNS.json"
    if not path.is_file():
        return {}
    ledger = json.loads(path.read_text(encoding="utf-8"))
    versions = ledger["versions"]
    for ident, values in ledger.get("journal_versions", {}).items():
        versions.setdefault(ident, []).extend(values)
    return versions


def journal_row(turn):
    row = {k: turn[k] for k in ("id", "at", "place", "player", "gm", "line", "kind", "roll")
           if k in turn}
    if turn.get("memory_pending") or (turn.get("review") or {}).get("memory_pending"):
        row["memory_pending"] = True
    return row


def retraction_ledger(state, commit, ident):
    """Build a proposal from an immutable submission. Never change the game."""
    import subprocess
    if not re.fullmatch(r"[a-f0-9]{40}", commit) or not PLAYED.fullmatch(ident):
        raise ValueError("Expected a complete commit SHA and turn ID")
    try:
        turn = json.loads(subprocess.check_output(
            ["git", "-C", str(state), "show", commit + ":recovery/TURN.json"],
            stderr=subprocess.PIPE))
    except (subprocess.CalledProcessError, ValueError) as error:
        raise ValueError("Commit does not contain a readable TURN") from error
    if (not isinstance(turn, dict) or turn.get("id") != ident
            or not isinstance(turn.get("gm"), str) or "d" not in turn):
        raise ValueError("Commit does not contain the requested TURN")
    path = Path(state) / "recovery/RETRACTED_TURNS.json"
    ledger = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    prose_hash = hashlib.sha256(turn["gm"].encode("utf-8")).hexdigest()
    for section, row in (("versions", turn), ("journal_versions", journal_row(turn))):
        values = ledger.setdefault(section, {}).setdefault(ident, [])
        # Repair only a demonstrable scene-hash mixup for this exact revision.
        if section == "versions" and prose_hash in values:
            values.remove(prose_hash)
        digest = turn_digest(row)
        if digest not in values:
            values.append(digest)
    return ledger


def is_retracted(turn, versions):
    digests = versions.get(turn.get("id")) if isinstance(turn, dict) else None
    if not digests:
        return False
    if "d" not in turn and "source_turn_sha256" in turn:
        return turn["source_turn_sha256"] in digests
    return turn_digest(turn) in digests


def _ordinal(value):
    if not PLAYED.fullmatch(str(value or "")):
        return None
    s, _, n = value.split(".")
    return int(s[1:]), int(n)


def deltas(state_dir):
    out = {}
    if state_dir is None:
        return out
    for path in sorted((Path(state_dir) / "archive/deltas").glob("session-*.jsonl")):
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                if raw.strip():
                    row = json.loads(raw)
                    if PLAYED.fullmatch(str(row.get("id", ""))) and isinstance(row.get("d"), dict):
                        out[row["id"]] = row["d"]
        except (OSError, ValueError):
            continue
    return out


def scopes(rows, patches):
    """Only primary turn deltas; absent/gapped session evidence is unknown."""
    result, scope, last = {}, None, None
    for row in sorted(rows, key=lambda r: _ordinal(r.get("id")) or (0, 0)):
        ident = row.get("id")
        order = _ordinal(ident)
        if not order or row.get("kind") in ("ooc", "technical", "void"):
            continue
        if last is None or order[0] != last[0] or order[1] != last[1] + 1:
            scope = None
        delta = row.get("d") if isinstance(row.get("d"), dict) else patches.get(ident)
        if not isinstance(delta, dict):
            scope = None
        else:
            listed = (delta.get("scene") or {}).get("present")
            if isinstance(listed, list):
                scope = {k for k in listed if isinstance(k, str)}
        if scope is not None:
            result[ident] = set(scope)
        last = order
    return result


def corrected_scope(rules, turn, scope):
    out = set(scope)
    for rule in rules:
        if turn in rule["duplicate_turns"] and rule["to"] in out:
            out.discard(rule["from"])
    return out


def speaker(rules, turn, label, names, scope=None):
    """Source-scoped correction, then unique full label or scoped exact name."""
    if REMOTE.search(label):
        return None
    canonical = identity.speech_actor(rules, turn, label, names)
    if canonical:
        return canonical
    clean = presence._clean(label)
    if not clean or "шики" in clean:
        return None
    exact = [k for k, entry in names.items() if clean in entry.get("forms", ())]
    if scope is not None:
        scoped = [k for k in exact if k in scope]
        if len(scoped) == 1:
            return scoped[0]
        # A unique partial name is useful only within the verified cast.
        if not exact:
            found = presence.resolve(label, {k: names[k] for k in scope if k in names}, scope=scope)
            if found in scope:
                return found
        return None
    # Without scene evidence, a generic role/one-word surname is not identity.
    if len(exact) == 1 and not presence._is_background(clean):
        entry = names[exact[0]]
        # Canonical mononyms (Баки, Канкуро) are names, not surname shortcuts.
        # Require the one-word label to be the only substantive name form.
        if len(clean.split()) >= 2 or all(len(form.split()) == 1 for form in entry.get("forms", ())):
            return exact[0]
    return None


def own_speech(text, actor, turn, names, rules, scope=None):
    from . import acquaint
    return [said for label, said in acquaint.lines(text)
            if said and speaker(rules, turn, label, names, scope) == actor]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Print a proposed retraction ledger without writing state")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--turn", required=True)
    args = parser.parse_args()
    print(json.dumps(retraction_ledger(args.state, args.commit, args.turn), ensure_ascii=False, indent=2))

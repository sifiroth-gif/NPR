"""Explicit causal branches for NPC intentions, not an additional narrator."""
import copy
import re

ID = re.compile(r"s\d+\.text\.\d+")
STATUSES = ("fulfilled", "partial", "failed", "abandoned")


def normalized(value):
    invalid = {"review_required": True}
    if not isinstance(value, dict) or set(value) != {"step", "options"}:
        return invalid
    step, options = value["step"], value["options"]
    if not isinstance(step, str) or not step.strip() or len(step) > 240:
        return invalid
    if not isinstance(options, list) or not 1 <= len(options) <= 8:
        return invalid
    for option in options:
        if not isinstance(option, dict) or set(option) != {"requires", "status", "outcome"}:
            return invalid
        if option["status"] not in STATUSES or not isinstance(option["outcome"], str) or not 0 < len(option["outcome"].strip()) <= 240:
            return invalid
        guards = option["requires"]
        if not isinstance(guards, list) or len(guards) > 8:
            return invalid
        for guard in guards:
            if not isinstance(guard, dict) or set(guard) != {"scope", "key", "equals"}:
                return invalid
            if guard["scope"] not in ("own_fact", "own_knowledge", "environment_thread"):
                return invalid
            if not isinstance(guard["key"], str) or not 0 < len(guard["key"]) <= 160:
                return invalid
            if type(guard["equals"]) not in (str, bool, int) or (isinstance(guard["equals"], str) and len(guard["equals"]) > 240):
                return invalid
            if guard["scope"] == "own_knowledge" and guard["equals"] is not True:
                return invalid
    return copy.deepcopy(value)


def _source(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


def condition(hot, actor, guard):
    scope, key, expected = guard["scope"], guard["key"], guard["equals"]
    card = (hot.get("cast") or {}).get(actor) or {}
    if scope == "own_fact":
        facts, since = card.get("facts"), card.get("since") or {}
        if not isinstance(facts, dict) or key not in facts or not _source(since.get("facts." + key)):
            return None
        actual = facts[key]
    elif scope == "own_knowledge":
        records = list(card.get("knowledge_provenance") or []) + list((hot.get("_npc_knowledge") or {}).get(actor) or [])
        return True if any(isinstance(row, dict) and row.get("claim") == key
                           and _source(row.get("source")) and row.get("actor", actor) == actor
                           for row in records) else None
    else:
        # External feasibility is not the NPC's own knowledge.
        thread = (hot.get("threads") or {}).get(key)
        if not isinstance(thread, dict) or not _source(thread.get("turn")) or "state" not in thread:
            return None
        actual = thread["state"]
    return type(actual) is type(expected) and actual == expected


def resolve(hot, actor, plan):
    causal = normalized(plan.get("causal"))
    if causal.get("review_required") or causal["step"] != plan.get("next"):
        return None
    for option in causal["options"]:
        checks = [condition(hot, actor, guard) for guard in option["requires"]]
        if False in checks:
            continue
        if None in checks:
            return None
        return {"status": option["status"], "outcome": option["outcome"]}
    return None

"""Time-window dispatch for independent events, before any literary call.

The plan/clock ledger owns occurrence. A card is not a new event or evidence
that the protagonist knows it. Only a confirmed, accessible interruption
cuts off a player's declaration; the unperformed suffix is not queued.
"""
from datetime import datetime, timedelta
import hashlib
import json

from . import player_gate, will


def _at(value):
    return datetime.fromisoformat(value)


def _ref(kind, *keys):
    return kind + ":" + hashlib.sha256("\0".join(keys).encode()).hexdigest()[:16]


def _card(source, at, kind, interrupt=False, conditional=False):
    return {"source": source, "at": at, "kind": kind,
            "priority": "interrupt_if_accessible" if interrupt else "resolve_before_player",
            "conditional": conditional}


def window(start, end):
    if _at(end) < _at(start):
        raise ValueError("Proposed action ends before the scene")
    return {"from": start, "until": end}


def world_cards(world, start, end, *, additional_present=()):
    """Deadlines already used by the routine gate, plus the unattended grace deadline."""
    lo, hi = _at(start), _at(end)
    present = set((world.get("scene") or {}).get("present") or []) | set(additional_present)
    rows = []
    for key, clock in (world.get("offscreen") or {}).get("clocks", {}).items():
        if not isinstance(clock, dict) or not clock.get("due") or clock.get("closed"):
            continue
        due = _at(clock["due"])
        if lo < due <= hi or (clock.get("interrupt") is True and due <= lo):
            rows.append(_card(_ref("clock", key), max(lo, due).isoformat(timespec="seconds"),
                              "clock", clock.get("interrupt") is True))
    for actor, key, plan, due in will.agendas(world):
        if not due:
            continue
        grace = due + timedelta(hours=will.GRACE_HOURS)
        moment = (max(lo, due) if lo < due <= hi or (due <= lo and actor in present)
                  else grace if lo < grace <= hi else None)
        if moment is not None:
            rows.append(_card(_ref("agenda", actor, key), moment.isoformat(timespec="seconds"),
                              "agenda", plan.get("interrupt") is True))
    return sorted(rows, key=lambda row: (row["at"], row["source"]))


def routine_background(world, start, end, cards, present, always=()):
    """Prove that every boundary is an unattended, deterministic grace expiry.

    A deadline itself still gives the arbiter the full decision interval. No
    clocks, chapter events, interventions or uncertain branches are inferred.
    Return only private expectations for checking the real HOT transition.
    """
    if not cards:
        return []
    if any(c["kind"] != "agenda" or c["priority"] != "resolve_before_player"
           or c["conditional"] for c in cards):
        return None
    here = set(present) | set(always) | set((world.get("scene") or {}).get("present") or [])
    plans = {_ref("agenda", actor, key): (actor, key, plan, due)
             for actor, key, plan, due in will.agendas(world)}
    expected = []
    for card in cards:
        if card["source"] not in plans:
            return None
        actor, key, plan, due = plans[card["source"]]
        if (actor in here or actor in ("player", "shiki") or not due or due > _at(start)
                or plan.get("interrupt") or plan.get("against_shiki") or plan.get("canon")
                or (not plan.get("if_unopposed") and "causal" not in plan)):
            return None
        grace = due + timedelta(hours=will.GRACE_HOURS)
        if not (_at(start) < grace <= _at(end)) or grace != _at(card["at"]):
            return None
        result = will.resolve_plan(world, actor, key, plan)
        if result is None:
            return None
        expected.append({"npc": actor, "plan": key, "status": result[0], "outcome": result[1]})
    return expected


def check_background(world, ident, expected):
    events = [event for event in (world.get("_will") or {}).get("happened", [])
              if event.get("turn") == ident]
    for row in expected:
        if sum(all(event.get(k) == v for k, v in row.items()) for event in events) != 1:
            raise ValueError("Unattended plan changed after arbitration")


def candidates(plan, packet, start, end):
    """Planning candidates, not promises: conditions may change within the interval."""
    if not plan:
        return []
    history = ((packet.get("narrative") or {}).get("progress") or {}).get("marks") or {}
    rows = []
    for event in json.loads(plan["content"]).get("events", []):
        if event["id"] in history or event["at"] > end or any(k in history for k in event["blocks"]):
            continue
        rows.append(_card("chapter:" + event["id"], max(start, event["at"]), "chapter",
                          event.get("interrupt") is True, not all(k in history for k in event["needs"])))
    return sorted(rows, key=lambda row: (row["at"], row["source"]))


def actual_chapter(locked):
    return [_card("chapter:" + row["id"], row["at"], "chapter", row.get("interrupt") is True)
            for row in locked.get("events", [])]


def dispatch(world, plan, packet, until):
    start = packet["lag"]["at"]
    return {**window(start, until),
            "cards": sorted(world_cards(world, start, until) + candidates(plan, packet, start, until),
                            key=lambda row: (row["at"], row["source"]))}


def confirm(player, start, end, planned_until, cards, interruption=None, background=None):
    """Resolve the causal boundary, not the prose. All time values are game time.

    A scheduled interrupt is either played at its causal boundary or explicitly
    remains background for a reason. Other independent events may also interrupt
    when the arbiter confirms a real channel or physical obstacle.
    """
    window(start, end)
    horizon = planned_until or end
    if _at(horizon) < _at(end):
        raise ValueError("Actual turn exceeds its proposed interval")
    due = {row["source"]: row for row in cards}
    background = [] if background is None else background
    if not isinstance(background, list):
        raise ValueError("Background resolutions must be a list")
    resolved = set()
    for row in background:
        if (not isinstance(row, dict) or set(row) != {"source", "reason"}
                or row["source"] not in due or row["source"] in resolved
                or not isinstance(row["reason"], str) or not row["reason"].strip()):
            raise ValueError("Invalid background event resolution")
        resolved.add(row["source"])
    card = None
    if interruption is not None:
        if not isinstance(interruption, dict) or set(interruption) != {"source", "at", "visible", "units"}:
            raise ValueError("Invalid interruption card")
        source, at = interruption["source"], interruption["at"]
        if (at != end or (source != "scene" and source not in due) or source in resolved
                or (source in due and due[source]["at"] != at)):
            raise ValueError("Interruption must stop the turn at its actual event boundary")
        if not isinstance(interruption["visible"], str) or not interruption["visible"].strip():
            raise ValueError("Interruption requires a perceivable fact or real physical obstacle")
        declared = player_gate.units(player)
        units = interruption["units"]
        if not isinstance(units, list) or len(units) != len(declared):
            raise ValueError("Interruption must account for the original declaration")
        cut = False
        for unit, part in zip(units, declared):
            if not isinstance(unit, dict) or set(unit) != {"outcome", "performed"}:
                raise ValueError("Invalid executed unit")
            status, text = unit["outcome"], unit["performed"]
            if not isinstance(text, str) or status not in {"spoken", "done", "attempt", "interrupted", "deferred", "delegated", "context"}:
                raise ValueError("Invalid interrupted disposition")
            if status == "deferred":
                if text:
                    raise ValueError("Deferred words/actions must not be performed")
                cut = True
            elif cut:
                raise ValueError("Later declaration cannot execute after the interruption")
            elif status == "interrupted":
                if part["type"] == "speech" and text and not part["source"].startswith(text):
                    raise ValueError("Interrupted speech must be a literal prefix of the player's words")
                if part["type"] == "speech" and text == part["source"]:
                    raise ValueError("Fully spoken speech is not interrupted")
                cut = True
            elif status == "spoken" and (part["type"] != "speech" or text != part["source"]):
                raise ValueError("Completed speech must retain the declaration")
            elif status == "done" and (part["type"] != "action" or text != part["source"]):
                raise ValueError("Completed action must retain the declaration")
            elif status in {"attempt", "delegated", "context"}:
                if not text.strip():
                    raise ValueError("Executed unit needs its performed part")
                if part["type"] == "speech" and text != part["source"]:
                    raise ValueError("A partial speech unit requires an interrupted disposition")
        if declared and not cut:
            # At the exact end a world event can take the next decision before
            # any unrequested continuation, even if the whole declaration is done.
            if _at(end) < _at(horizon):
                raise ValueError("Earlier interruption must delimit the unexecuted declaration")
        resolved.add(source)
        card = {"source": source, "at": at, "visible": interruption["visible"],
                "planned_until": horizon, "units": units, "priority": "interrupt_player",
                "rule": "Показать только выполненную часть заявки, затем доступное событие. Остаток не исполнять; новое решение игрока."}
    missing = [row["source"] for row in cards if row["priority"] == "interrupt_if_accessible"
               and row["source"] not in resolved]
    if missing:
        raise ValueError("Due interrupting event requires an interruption or grounded background resolution")
    return card

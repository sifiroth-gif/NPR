"""Temporal source navigation over existing entity and knowledge records.

Keep objective fact, acquisition, belief, observation and correction distinct.
No guessed interval or knowledge from a name mention. This is a read-only
projection of explicitly recorded metadata, not an all-knowing NPC memory.
"""
from __future__ import annotations

from . import entity_memory, hot
from .episode import ID


def _before(turn, cursor):
    return isinstance(turn, str) and ID.fullmatch(turn) and hot.turn_number(turn) <= hot.turn_number(cursor)


def _end_of_day(at):
    return at + "T23:59:59" if isinstance(at, str) and len(at) == 10 else at


def _ledger(memory):
    try:
        return entity_memory.load(memory.state)
    except (OSError, ValueError, KeyError, TypeError):
        return {"entities": {}}


def _evidence(memory, fact, allowed):
    source = fact.get("source")
    return (fact.get("visibility") == "player_known" and
            _before(source, memory.ctx.nxt["cursor"]) and
            (allowed is None or source in allowed) and memory.scene(source) is not None)


def _successor(card, fact):
    return next((f for f in card.get("facts", [])
                 if f.get("id") == fact.get("superseded_by")), None) if fact.get("superseded_by") else None


def historical_sources(memory, actors, at, *, existing=(), limit=8):
    """A date query may need evidence from earlier or later dates.
    This selects source IDs only, not inferred facts or historical NPC knowledge.
    Keep explicitly requested IDs; never exceed the context limit.
    """
    at = _end_of_day(at)
    selected = list(dict.fromkeys(existing))
    if not at:
        return []
    ledger = _ledger(memory)
    for actor in dict.fromkeys(actors):
        card = ledger.get("entities", {}).get(actor, {})
        for fact in reversed(card.get("facts", [])):
            if not _evidence(memory, fact, None):
                continue
            successor = _successor(card, fact)
            if successor and not _evidence(memory, successor, None):
                successor = None
            if entity_memory.historical_status(fact, at, successor) != "within_recorded_window":
                continue
            needed = [fact["source"]] + ([successor["source"]] if successor else [])
            new = [i for i in dict.fromkeys(needed) if i not in selected]
            if len(selected) + len(new) <= limit:
                selected.extend(new)
    return [i for i in selected if i not in existing]


def view(memory, actors, query="", *, at=None, allowed=None):
    world = getattr(memory.ctx, "world", {})
    cursor = memory.ctx.nxt["cursor"]
    historical = at is not None
    at = _end_of_day(at or (world.get("cursor") or {}).get("at"))
    result = {}
    ledger = _ledger(memory)
    for actor in actors:
        entries = []
        card = ledger.get("entities", {}).get(actor, {})
        for fact in card.get("facts", []):
            if not _evidence(memory, fact, allowed):
                continue
            successor = _successor(card, fact) if historical else None
            if successor and not _evidence(memory, successor, allowed):
                successor = None
            if historical:
                status = entity_memory.historical_status(fact, at, successor)
                # Retrospective truth may be documented later than the event.
                # This does NOT establish any actor's contemporaneous knowledge.
            else:
                if at and fact.get("recorded_at") and fact["recorded_at"] > at:
                    continue
                status = "superseded" if fact.get("superseded_by") else (
                    "within_recorded_window" if entity_memory.active_at(fact, at) else "outside_recorded_window")
            entry = {k: fact[k] for k in ("id", "field", "value", "source", "valid_from",
                     "valid_until", "observed_at", "event_at", "recorded_at", "superseded_by",
                     "certainty", "authority") if k in fact} | {"record_type": "world_fact", "status": status}
            if historical and status == "within_recorded_window" and successor:
                entry["replacement_evidence"] = {"source": successor["source"],
                                                 "valid_from": successor["valid_from"]}
            entries.append(entry)
        cast = (world.get("cast") or {}).get(actor) or {}
        for item in cast.get("knowledge_provenance") or []:
            acquired = item.get("turn")
            source = item.get("source")
            if (item.get("visibility", "player_known") != "player_known"
                    or item.get("actor", actor) != actor or not _before(acquired, cursor)
                    or not _before(source, cursor)):
                continue
            acquired_row = memory.ctx.episode.record(acquired)
            if not acquired_row or (at and (not acquired_row.get("at") or acquired_row["at"] > at)):
                continue
            if (allowed is not None and not {source, acquired}.issubset(allowed)):
                continue
            if memory.scene(source) is None or memory.scene(acquired) is None:
                continue
            entries.append({k: item[k] for k in ("claim", "source", "turn", "channel", "certainty")
                            if k in item} | {"record_type": "acquired_claim", "holder": actor})
        if entries:
            result[actor] = entries[-12:]
    return {"by_actor": result, "as_of": at,
            "mode": "retrospective_world" if historical else "current_context",
            "rule": "Историческая действительность по ныне принятым источникам не означает знания персонажа в ту дату. "
                    "within_recorded_window — подтверждённый интервал; unknown_window — недостаточно границ. "
                    "Замещение без подтверждённой даты или исправление не восстанавливает ошибку как прошлую истину. "
                    "Зарегистрированный факт, полученное сообщение и убеждение различны. "
                    "Источник не доказывает истинность чужого сообщения; неизвестные интервалы не восстанавливать. "
                    "Не считать это полным перечнем знаний персонажа."}

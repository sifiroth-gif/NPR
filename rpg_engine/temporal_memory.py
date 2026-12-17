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


def view(memory, actors, query="", *, at=None, allowed=None):
    world = getattr(memory.ctx, "world", {})
    cursor = memory.ctx.nxt["cursor"]
    at = at or (world.get("cursor") or {}).get("at")
    # Date-only requests include the full stated game day.
    if isinstance(at, str) and len(at) == 10:
        at += "T23:59:59"
    result = {}
    try:
        ledger = entity_memory.load(memory.state)
    except (OSError, ValueError, KeyError, TypeError):
        ledger = {"entities": {}}
    for actor in actors:
        entries = []
        card = ledger.get("entities", {}).get(actor, {})
        for fact in card.get("facts", []):
            if fact.get("visibility") != "player_known":
                continue
            source = fact.get("source")
            if (allowed is not None and source not in allowed) or not _before(source, cursor) or memory.scene(source) is None:
                continue
            # A historical value cannot be projected as current simply
            # because its superseding record lacks a known validity date.
            if at and fact.get("recorded_at") and fact["recorded_at"] > at:
                continue
            status = "superseded" if fact.get("superseded_by") else (
                "within_recorded_window" if entity_memory.active_at(fact, at) else "outside_recorded_window")
            entries.append({k: fact[k] for k in ("id", "field", "value", "source", "valid_from",
                           "valid_until", "observed_at", "event_at", "recorded_at", "superseded_by",
                           "certainty", "authority") if k in fact} | {"record_type": "world_fact", "status": status})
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
    return {"by_actor": result,
            "rule": "Зарегистрированный факт, полученное сообщение и убеждение различны. "
                    "Источник не доказывает истинность чужого сообщения; неизвестные интервалы не восстанавливать. "
                    "Не считать это полным перечнем знаний персонажа."}

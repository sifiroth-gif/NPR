"""Small GM-only reading index over accepted play. No world writes or prose scoring.

The player may return to a subject without agreeing to pursue a quest. Word
matches locate sources, never establish interest, knowledge or an event.
"""
from __future__ import annotations

from collections import defaultdict
import re

from . import authorial
from .heuristic_history import stem, tokens

# First unplayed turn when the director was added. Historical packs stay historical.
START = (48, 75)
KEY = re.compile(r"[a-zA-Z0-9_-]{1,80}")
META = re.compile(r"(?im)^\s*(?:мастеру|ведущему)\b")
COMMON = {stem(w) for w in "просто почему сейчас вообще потом можно конечно вдруг значит "
          "снова тогда очень только другой какой такой шики сказать спросить посмотреть "
          "дальше продолжай продолжить думаю наверное действительно который сколько".split()}


def _terms(text):
    """Use only the in-game part for navigation. Never export private player text."""
    if not isinstance(text, str):
        return set()
    words = tokens(META.split(text, 1)[0])
    return {stem(w) for w in words if 5 <= len(w) <= 36} - COMMON


def _returns(episode, player):
    # Reuse Episode's amendment, publication, location and retraction filters.
    # Require the subject in both the request and its published scene. A mere
    # intention, interruption or NPC monologue does not prove a shared fact.
    turns = list(episode.recent)
    terms = {}
    for ident in turns:
        row = episode.records[ident]
        terms[ident] = _terms(row.get("player")) & _terms(episode.recent[ident])
    focus = _terms(player) if player is not None else set().union(*(terms[i] for i in turns[-3:]))
    if not focus:
        return []
    matches = defaultdict(list)
    for ident in turns:
        for term in terms[ident] & focus:
            matches[term].append(ident)
    # Only route to the scenes. Never echo the declaration as performed speech.
    pairs = {(ids[0], ids[-1]) for ids in matches.values() if len(ids) > 1}
    return [list(pair) for pair in sorted(pairs, key=lambda p: (
        authorial._pair(p[1]), authorial._pair(p[0])), reverse=True)[:3]]


def _ids(values):
    if not isinstance(values, list):
        return set()
    return {v for v in values if isinstance(v, str) and KEY.fullmatch(v)}


def _lines(world, cursor, player):
    scene = world.get("scene") or {}
    present = _ids(scene.get("present")) - {"shiki"}
    focus = _terms(player if player is not None else (world.get("last") or {}).get("player"))
    ranked = []
    for key, row in (world.get("threads") or {}).items():
        if not isinstance(row, dict) or not isinstance(key, str) or not KEY.fullmatch(key):
            continue
        source = row.get("turn")
        number = authorial._pair(source)
        if (row.get("closed") or row.get("hidden") or row.get("gm_only")
                or not (0, 0) < number <= authorial._pair(cursor)):
            continue
        actors = _ids(row.get("actors")) - {"shiki"}
        here = actors & present
        related = len(focus & _terms(row.get("state"))) >= 2
        reason = ("updated" if source == cursor else "present" if here else
                  "words" if related else "background")
        item = {"id": key, "turn": source, "via": reason}
        if here:
            item["present"] = sorted(here)[:4]
        score = (reason != "background", source == cursor, bool(here), related, number, key)
        ranked.append((score, item, actors, _ids(row.get("assets"))))
    ranked.sort(reverse=True)
    # A shared resource is a possible intersection, never a collision by fiat.
    # Include its other line even if that line was last touched long ago.
    selected = [item for score, item, _, _ in ranked if score[0]][:5]
    links = []
    for score, row, actors, assets in ranked:
        if not score[0] or len(links) >= 3:
            break
        if row not in selected:
            continue
        for _, other, people, things in ranked:
            if other == row or len(links) >= 3:
                continue
            pair = sorted([row["id"], other["id"]])
            if any(link["lines"] == pair for link in links):
                continue
            common = (actors & people & present) or (assets & things)
            if not common or (other not in selected and len(selected) >= 5):
                continue
            if other not in selected:
                selected.append(other)
            kind = "actor" if actors & people & present else "asset"
            links.append({"lines": pair, kind: min(common)})
    for _, row, _, _ in ranked:
        if len(selected) >= 5:
            break
        if row not in selected:
            selected.append(row)
    result = {}
    if selected:
        result["threads"] = selected
    if links:
        result["intersections"] = links
    if len(ranked) > len(selected):
        result["more"] = len(ranked) - len(selected)
    return result


def compose(world, packet, episode=None, *, player=None):
    """Derive optional pointers. No TURN fields, new deadlines or hidden plan input."""
    cursor = packet.get("cursor")
    if (authorial._pair(packet.get("next_id")) < START or not cursor
            or cursor != (world.get("cursor") or {}).get("id")
            or packet.get("fold_errors") or packet.get("state_errors")
            or (packet.get("lag") or {}).get("recorded_turn", cursor) != cursor
            or (packet.get("lag_status") or {}).get("write_allowed") is False):
        return {}
    result = _lines(world, cursor, player)
    if episode and episode.nxt.get("cursor") == cursor and cursor in episode.recent:
        returns = _returns(episode, player)
        if returns:
            result["returns"] = returns
    if not result:
        return {}
    return {"as_of": cursor, **result}

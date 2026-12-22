"""Reference-first writer request. No summarization or frozen live state."""
from __future__ import annotations

import copy
import json
import re


def _ordered(value):
    if isinstance(value, dict):
        return {key: _ordered(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_ordered(item) for item in value]
    return value


def _pointer(path, key):
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _fingerprint(value):
    # Only large identical values: do not replace short names, dates, IDs,
    # negations or numbers. The complete original is always still on the wire.
    if isinstance(value, str):
        return ("text", value) if len(value) >= 180 else None
    if isinstance(value, (dict, list)):
        if isinstance(value, dict) and "$same_as" in value:
            return None
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return ("json", raw) if len(raw) >= 512 else None
    return None


def _intern(value, path, seen, *, replace=True, register=True):
    key = _fingerprint(value)
    if key is not None:
        if replace and key in seen:
            return {"$same_as": seen[key]}
        if register:
            seen.setdefault(key, path)
    if isinstance(value, dict):
        return {k: _intern(v, _pointer(path, k), seen, replace=replace, register=register)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_intern(v, _pointer(path, i), seen, replace=replace, register=register)
                for i, v in enumerate(value)]
    return value


def deduplicate(data):
    """Lossless exact-reference encoding of the live input only."""
    return _intern(data, "input#", {})


def pack_lookup(result, initial):
    """Do not resend a complete value already in the initial input.

    References point only into the initial user message, so they remain
    valid even if the provider needs an output-envelope repair. No truncation.
    """
    seen = {}
    _intern(initial, "input#", seen, replace=False)
    return _intern(result, "lookup#", seen, register=False)


WIRE_GUIDE = (
    "В данных запроса объект {\"$same_as\":\"input#/…\"} означает точную копию "
    "значения по JSON Pointer в исходном пользовательском пакете. "
    "Это не пропуск, не гипотеза и не новая версия: читай значение по указанному пути "
    "(~1 — /, ~0 — ~). Не цитируй технические ссылки в прозе. "
    "Все правила проекта даны полными текстами; ссылки устраняют лишь точные повторы данных."
)


def pack(data):
    """Move reference data to a stable prefix and omit exact duplicate fields.

    All reference sections are read anew from current sources. The current
    situation, body, relationships, knowledge, history and corrections stay live.
    """
    if not isinstance(data.get("literary_memory"), dict) or "literary_reference" in data:
        return data
    live = copy.deepcopy(data)
    memory = live["literary_memory"]
    stable = {}
    shared = live.get("shared_game_context")
    if isinstance(shared, dict):
        # The complete SHIKI.md is in the system rule prefix. This field is
        # only a subset of that exact file, with no mutable information.
        if "shiki_portrait" in memory:
            memory.pop("shiki_portrait")
            stable["shiki_portrait_source"] = "campaigns/shiki/SHIKI.md (полный текст в правилах)"
        # Corrections change rarely; place the complete list before live
        # state and actor-dependent references for prefix cache reuse.
        if "PLAYER_CORRECTIONS" in shared:
            stable["PLAYER_CORRECTIONS"] = shared.pop("PLAYER_CORRECTIONS")
            shared["PLAYER_CORRECTIONS"] = {"$same_as": "input#/literary_reference/PLAYER_CORRECTIONS"}
    elif "shiki_portrait" in memory:
        stable["shiki_portrait"] = memory.pop("shiki_portrait")
    family = {}
    for actor, row in sorted(memory.get("family", {}).items()):
        entry = {k: row.pop(k) for k in ("name", "established") if k in row}
        if entry:
            family[actor] = entry
    if family:
        stable["family_identity"] = family
    characters = {}
    for actor, row in sorted(memory.get("people", {}).items()):
        entry = {}
        card = row.get("card")
        if isinstance(card, str):
            parts = re.split(r"(?m)^(?=## )", card)
            fixed, active = [], []
            for part in parts:
                (fixed if part.startswith(("## Постоянное", "## Характер")) else active).append(part)
            if fixed:
                entry["card_reference_sections"] = "".join(fixed)
                row["card"] = "".join(active)
        if "author_only_character" in row:
            entry["author_only_character"] = row.pop("author_only_character")
        if entry:
            characters[actor] = entry
        visible = live.get("people", {}).get(actor)
        current = row.get("current", {})
        if isinstance(visible, dict) and isinstance(current, dict):
            for key in list(visible):
                if key in current and visible[key] == current[key]:
                    del visible[key]
    if characters:
        stable["character_reference"] = characters
    # Keep the largest universally stable reference first, before roster-dependent data.
    reference = {key: _ordered(value) for key, value in stable.items()}
    # Keep historical material before the current decision. A new scene can
    # have a completely different roster, place and physical situation.
    scene = live.pop("scene_context", None)
    if scene is not None:
        for field in ("episode", "history"):
            if previous := scene.pop(field, None):
                memory[field] = previous
        if scene.get("heading"):
            scene.pop("time", None)
        if scene.get("author_context") == live.get("arbiter_context"):
            scene.pop("author_context", None)
        if scene.get("change") == scene.get("outcome"):
            scene.pop("change", None)
        if scene.get("setting") == scene.get("place"):
            scene.pop("setting", None)
        if scene.get("shiki") == " ".join((scene.get("continuity") or {}).values()):
            scene.pop("shiki")
        if past := memory.get("historical_context"):
            for actor, card in list(past.get("cards", {}).items()):
                current = memory.get("people", {}).get(actor, {})
                raw = data["literary_memory"].get("people", {}).get(actor, {})
                if current and all(raw.get(k) == v for k, v in card.items()):
                    del past["cards"][actor]
            for ident, rec in past.get("sources", {}).items():
                for field in ("episode", "history"):
                    if rec.get("gm") and rec["gm"] == memory.get(field, {}).get(ident):
                        rec.pop("gm")
                        rec["see"] = field + "." + ident
                        break
        for key in ("turn_id", "present", "player", "units", "interruption_card",
                    "arbiter_context", "peer_answer", "confirmed_inventory_changes"):
            if key in live:
                value = live.pop(key)
                if value or key in ("player", "present", "units"):
                    scene[key] = value
        # The arbiter's decision and the player's actual voice have the last
        # word, even if a past episode contained a similar question.
        for unit in scene.get("units", []):
            unit["speaker" if unit["type"] == "speech" else "actor"] = "Мугами Шики"
        if "player" in scene:
            scene["declaration"] = {"actor": "Мугами Шики", "original": scene.pop("player"),
                                    "sequence": scene.pop("units", [])}
        limits = []
        if (cut := scene.get("interruption_card")) is not None:
            if not isinstance(cut, dict) or not isinstance(cut.get("visible"), str) or not cut["visible"].strip():
                raise ValueError("Missing visible interruption")
            limits.append(cut["visible"])
        if reaction := scene.get("reaction"):
            limits.append(reaction.pop("status", "Окно реакции открыто."))
        if limits:
            scene["boundary"] = " ".join(limits)
        if "boundary" in scene:
            scene["stop_at"] = scene.pop("boundary")
        live["current_scene"] = scene
    packed = {"literary_reference": reference, **live}
    return deduplicate(packed) if isinstance(shared, dict) else packed


def reading_sources(packet):
    """For private literary exploration only. Emit IDs, never project prose or plans.

    The current author can open the references first and formulate a different
    question. This does not alter pack(), a provider request or campaign state.
    """
    from .authorial import _pair
    cursor = packet.get("cursor")
    ceiling = _pair(cursor)
    if (ceiling == (0, 0) or packet.get("fold_errors") or packet.get("state_errors")
            or (packet.get("lag") or {}).get("recorded_turn", cursor) != cursor
            or (packet.get("lag_status") or {}).get("write_allowed") is False):
        return {}
    scene, story = packet.get("scene_context") or {}, packet.get("story") or {}
    groups = {"cursor": [cursor]}
    if scene.get("as_of") == cursor:
        groups["episode"] = [s.get("id") for s in scene.get("episode_sources", ()) if isinstance(s, dict)]
    if story.get("as_of") == cursor:
        for key in ("across_place", "returns"):
            groups[key] = [i for pair in story.get(key, ()) if isinstance(pair, list) for i in pair]
        groups["threads"] = [t.get("turn") for t in story.get("threads", ())
                             if isinstance(t, dict) and t.get("via") in ("updated", "present", "words")]
    echo = packet.get("echo")
    if isinstance(echo, dict) and _pair(echo.get("from")) < ceiling:
        groups["echo"] = [echo.get("from")]
    return {k: ids for k, values in groups.items()
            if (ids := list(dict.fromkeys(i for i in values if isinstance(i, str)
                         and (0, 0) < _pair(i) <= ceiling)))}

"""Reference-first writer request. No summarization or frozen live state."""
from __future__ import annotations

import copy
import re


def _ordered(value):
    if isinstance(value, dict):
        return {key: _ordered(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_ordered(item) for item in value]
    return value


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
    if "shiki_portrait" in memory:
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
    return {"literary_reference": reference, **live}

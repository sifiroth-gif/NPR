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
    return {
        "literary_reference": reference,
        "context_layout": (
            "literary_reference и literary_memory вместе образуют авторскую память; "
            "постоянные разделы карточек в первом блоке, текущее состояние, история, "
            "отношения и поправки во втором. Для people полные текущие сведения "
            "в literary_memory.people.current, верхний people содержит только "
            "дополнительные или отличающиеся поля. Свежие подтверждённые сведения "
            "и заявка имеют прежний приоритет; авторское знание не равно знанию героя."
        ),
        **live,
    }

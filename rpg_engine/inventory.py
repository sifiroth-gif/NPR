"""Persistent personal loadout: one ledger (HOT.things), one readable projection.

Location codes: worn, held, in:<container ID>, home:<place>, unknown.
Unknown stock is represented by absence of count, not zero or a restored stock.
A container move never moves its contents out of the container.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

PATH = "recovery/INVENTORY.json"
SCHEMA = "npr-inventory/1"
LEGACY = frozenset({"fuchikage_hat", "shiki_carried_gear_s35", "shiki_medical_kit",
                    "market_kunai_s37_062", "market_senbon_s37_062", "market_pouches_s37_062"})


def tracked(key):
    return isinstance(key, str) and (key.startswith("inv_") or key in LEGACY)


def view(hot):
    if not (hot.get("shiki") or {}).get("inventory_version"):
        return None
    return {"schema": SCHEMA, "cursor": (hot.get("cursor") or {}).get("id"),
            "items": {k: copy.deepcopy(v) for k, v in (hot.get("things") or {}).items() if tracked(k)}}


def refresh(hot):
    snapshot = view(hot)
    if snapshot is None:
        return
    worn, held, stored, uncertain = [], [], [], []
    for key, row in snapshot["items"].items():
        if row.get("holder") not in ("shiki", "Шики"):
            continue
        label = row.get("name", key)
        where = row.get("where", "unknown")
        if where == "worn":
            worn.append(label)
        elif where == "held":
            held.append(label)
        elif isinstance(where, str) and where.startswith("home:"):
            stored.append(label)
        elif where == "unknown" or where is None:
            uncertain.append(label)
    hot["shiki"]["equipment"] = (
        "Надето: " + (", ".join(worn) or "нет подтверждённых предметов") +
        ". В руках: " + (", ".join(held) or "ничего подтверждённого") +
        ". Снято и хранится дома: " + (", ".join(stored) or "нет подтверждённых предметов") +
        ". Содержимое и неопределённые остатки — INVENTORY.json."
    )


def initialize(state_dir, hot):
    """One-time, exact-cursor migration of verified items; never overwrite a later ledger."""
    if (hot.get("shiki") or {}).get("inventory_version"):
        refresh(hot)
        return False
    path = Path(state_dir) / PATH
    if not path.is_file():
        return False
    seed = json.loads(path.read_text(encoding="utf-8"))
    if seed.get("schema") != SCHEMA or seed.get("cursor") != (hot.get("cursor") or {}).get("id"):
        return False
    items = seed.get("items")
    if not isinstance(items, dict) or not items or any(
            not tracked(k) or not isinstance(v, dict) or not v.get("name") or
            ("count" in v and (type(v["count"]) is not int or v["count"] < 0))
            for k, v in items.items()):
        raise ValueError("Invalid inventory seed")
    hot.setdefault("things", {}).update(copy.deepcopy(items))
    hot.setdefault("shiki", {})["inventory_version"] = 1
    refresh(hot)
    return True


def write(state_dir, hot):
    snapshot = view(hot)
    if snapshot is None:
        return False
    path = Path(state_dir) / PATH
    data = json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    return True


def confirmed(changes):
    if changes is None:
        return {}
    if not isinstance(changes, dict) or any(not tracked(k) or not isinstance(v, dict)
                                            for k, v in changes.items()):
        raise ValueError("Inventory changes require tracked item IDs and d.things transitions")
    return copy.deepcopy(changes)

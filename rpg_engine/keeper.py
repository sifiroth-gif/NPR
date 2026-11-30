"""Поправка хранителя к сюжету и линиям — без участия ведущего.

Планировщик и линии ведёт ведущий через ``d.plot`` и ``d.threads``. Когда он
забывает (сыгранное побочное событие так и висит в очереди, линия описывает
состояние трёх сессий назад), хранитель пишет
``memory/_curated/keeper.GM_ONLY.json``::

    {"threads": {"ключ": {"closed": "исход"} | {"state": "…"}},
     "plot": {"ключ": {"closed": "исход"} | {"status": "active", "limit": {...}, "notes": [...]}},
     "truth": {"ключ": "скрытый факт мира"}}

Применяется один раз на версию файла, после ходов: сцену событиям не
засчитывает и сыгранного не переписывает.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import aging, continuity_guard, plot

SEED = "memory/_curated/keeper.GM_ONLY.json"


def restore_rejected_things(state_dir, hot, rows):
    """Recover a rejected new-item row with a misplaced 'place' field.

    Require the exact audited cursor and original delta; never invent a
    transition, revive an archived/removed item, or apply after later play.
    """
    cursor = (hot.get("cursor") or {}).get("id")
    at = (hot.get("cursor") or {}).get("at")
    if not cursor or not at:
        return
    fold = hot.setdefault("fold", {})
    done = fold.setdefault("keeper_restored_things", [])
    for row in rows or []:
        if not isinstance(row, dict) or row.get("cursor") != cursor:
            continue
        key, source = row.get("key"), row.get("source")
        if not isinstance(key, str) or not isinstance(source, str):
            continue
        import re
        match = re.fullmatch(r"s(\d+)\.text\.\d+", source)
        if not match or source > cursor:
            continue
        ident = f"{source}:{key}"
        if ident in done or key in (hot.get("things") or {}):
            continue
        if any(x.get("key") == key for x in hot.get("things_gone") or []):
            continue
        if key in aging.load(state_dir, "things"):
            continue
        path = Path(state_dir) / "archive/deltas" / f"session-{int(match.group(1)):03d}.jsonl"
        try:
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except (OSError, ValueError):
            continue
        patches = [(r.get("d") or {}).get("things", {}).get(key) for r in records
                   if r.get("id") == source]
        if len(patches) != 1 or not isinstance(patches[0], dict):
            continue
        original = patches[0]
        item = original.get("new")
        if (not isinstance(item, dict) or "place" not in item or "where" in item
                or set(item) - set(continuity_guard.FIELDS) != {"place"}
                or not original.get("why")
                or any(key in ((r.get("d") or {}).get("things") or {})
                       for r in records if source < str(r.get("id") or "") <= cursor)):
            continue
        fixed = dict(item)
        fixed["where"] = fixed.pop("place")
        continuity_guard.apply_things(hot, {"things": {key: {"new": fixed, "why": original["why"]}}}, source, at)
        if key in (hot.get("things") or {}):
            # A later played confirmation can update the description only.
            confirmation = row.get("confirmation") or {}
            cited = confirmation.get("source")
            needle = confirmation.get("contains")
            value = confirmation.get("state")
            if (isinstance(cited, str) and source <= cited <= cursor
                    and isinstance(needle, str) and needle
                    and isinstance(value, str) and value
                    and any(r.get("id") == cited and any(
                        needle in str(rule) for rule in (r.get("d") or {}).get("canon+", []))
                        for r in records)):
                continuity_guard.apply_things(hot, {"things": {key: {"now": {"state": value}}}}, cited, at)
            done.append(ident)


def apply(state_dir, hot):
    path = Path(state_dir) / SEED
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if data.get("restore_rejected_things"):
        restore_rejected_things(state_dir, hot, data["restore_rejected_things"])
    body = {k: data.get(k) for k in ("threads", "plot", "truth")}
    digest = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    fold = hot.setdefault("fold", {})
    if fold.get("keeper_delta") == digest:
        return False
    cursor = hot.get("cursor") or {}
    at, turn = cursor.get("at"), f"keeper@{cursor.get('id')}"
    threads = hot.setdefault("threads", {})
    for key, patch in (body["threads"] or {}).items():
        if not isinstance(patch, dict):
            continue
        if patch.get("closed"):
            closed = threads.pop(key, None)
            if closed is not None:
                hot.setdefault("offscreen", {}).setdefault("resolved", []).append(
                    {"id": f"thread:{key}", "at": at, "turn": turn, "outcome": patch["closed"]})
        elif key in threads or patch.get("state"):
            threads.setdefault(key, {}).update(patch)
            threads[key]["turn"] = turn
    _plot, events = plot._events(hot)
    for key, patch in (body["plot"] or {}).items():
        if not isinstance(patch, dict):
            continue
        if patch.get("closed"):
            if key in events:
                plot._close(_plot, events, key, patch["closed"], turn, at)
            continue
        if patch.get("drop"):   # перепланировка: снимается только ни разу не начатое событие
            event = events.get(key) or {}
            if event.get("status") == "queued" and not event.get("scenes"):
                events.pop(key)
            continue
        event = events.setdefault(key, {"id": key, "kind": patch.get("kind") or "side", "status": "queued",
                                        "opened": turn, "opened_at": at, "scenes": 0})
        for field in plot.FIELDS:
            if field in patch and patch[field] is not None:
                event[field] = patch[field]
    truth = hot.setdefault("offscreen", {}).setdefault("truth", {})
    for key, fact in (body["truth"] or {}).items():   # скрытая правда хранителя: только GM_ONLY
        if fact:
            truth[key] = fact
    fold["keeper_delta"] = digest
    return True

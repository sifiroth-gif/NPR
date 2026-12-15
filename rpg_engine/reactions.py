"""Persisted reaction windows. A message boundary is not a combat round."""
from __future__ import annotations

import copy
import re

START = (45, 29)
MODES = {"response", "accept", "prepared"}
IMMEDIATE = {"reflex", "unavoidable", "prepared", "nonattack"}


def enabled(turn):
    m = re.fullmatch(r"s(\d+)\.text\.(\d+)", str(turn.get("id", "")))
    return bool(m and tuple(map(int, m.groups())) >= START)


def require(ok, message):
    if not ok:
        raise ValueError("REACTION_WINDOW: " + message)


def string(s, n=500):
    return isinstance(s, str) and 0 < len(s.strip()) <= n


def transition(previous, turn, foes=None):
    """Pure state transition. Opening an attack does not resolve its hit."""
    if not enabled(turn) and previous is None:
        return None
    d = turn.get("d") or {}
    if turn.get("kind") in ("ooc", "technical", "void"):
        require(not d.get("fight"), "OOC не меняет боевое окно")
        return copy.deepcopy(previous)
    f = d.get("fight") or {}
    rx = f.get("reaction", {})
    require(isinstance(rx, dict) and set(rx) <= {"open", "resolve"}, "reaction: open/resolve")
    op, res = rx.get("open"), rx.get("resolve")
    rolls = list(d.get("rolls") or []) + list(f.get("rolls") or [])
    tagged = [r for r in rolls if r.get("reaction_id")]
    require(bool(previous) == bool(res), "сначала разреши сохранённое окно")
    if previous:
        require(isinstance(res, dict) and res.get("id") == previous["id"], "неверный ID окна")
        require(res.get("mode") in MODES and string(res.get("action")), "укажи ответ игрока")
        require(not f.get("start"), "не открывай новый бой поверх ожидающей атаки")
        attacks = {a["key"]: a for a in previous["attacks"]}
        seen = set()
        for r in tagged:
            key = r.get("attack")
            a = attacks.get(key)
            require(r.get("reaction_id") == previous["id"] and a and key not in seen,
                    "неизвестная или повторная атака окна")
            require(r.get("by") == a["by"] and r.get("vs", "shiki") == "shiki"
                    and r.get("skill") == a["skill"] and r.get("risk") == a["risk"]
                    and string(r.get("vs_skill"), 40) and r.get("kind") != "world",
                    "источник, умение и риск неизменны; защита выбирается по заявке")
            require(type(r.get("value")) is int and 1 <= r["value"] <= 20
                    and type(r.get("cat")) is int and 1 <= r["cat"] <= 7,
                    "нужна кость и категория фактического столкновения")
            seen.add(key)
        cancelled = res.get("cancelled", [])
        require(isinstance(cancelled, list), "cancelled: список")
        for c in cancelled:
            require(isinstance(c, dict) and c.get("attack") in attacks and c["attack"] not in seen
                    and string(c.get("reason")) and string(c.get("evidence"), 2000)
                    and c["evidence"] in turn.get("gm", ""),
                    "отмена только при исчезнувшей угрозе, с цитатой причины")
            seen.add(c["attack"])
        require(seen == set(attacks), "не все угрозы окна разрешены")
    else:
        require(not tagged, "нет окна для этого броска")
    for r in rolls:
        if r.get("kind") == "world" or not r.get("by") or r.get("by") == "shiki" or r.get("vs", "shiki") != "shiki" or r.get("reaction_id"):
            continue
        require(r.get("reaction_mode") in IMMEDIATE and string(r.get("reaction_reason")),
                "бросок против Шики: открой окно либо обоснуй reflex/unavoidable/prepared/nonattack")
        if r["reaction_mode"] == "reflex":
            require(string(r.get("vs_skill"), 40) and type(r.get("value")) is int and 1 <= r["value"] <= 20
                    and type(r.get("cat")) is int and 1 <= r["cat"] <= 7,
                    "спасбросок: защитное умение, d20 и категория обязательны")
    for w in f.get("wounds") or []:
        if w.get("reaction_id"):
            require(previous and w["reaction_id"] == previous["id"], "рана неразрешённого окна")
    if op is None:
        return None
    require(isinstance(op, dict) and op.get("id") == turn["id"] and not f.get("end"),
            "открытие окна требует ID хода и незакрытого боя")
    require(all(string(op.get(k)) for k in ("perception", "position", "window")),
            "опиши восприятие, позицию и оставшуюся физическую возможность")
    attacks = op.get("attacks")
    require(isinstance(attacks, list) and 1 <= len(attacks) <= 6, "окно содержит 1–6 угроз")
    keys = set()
    for a in attacks:
        require(isinstance(a, dict) and all(string(a.get(k), 80 if k in ("key","by","skill") else 500)
                for k in ("key","by","skill","threat","risk")), "угроза: key/by/skill/threat/risk")
        require(a["key"] not in keys and a["by"] != "shiki", "уникальный ключ, источник не Шики")
        if foes is not None:
            require(a["by"] in foes and foes[a["by"]].get("status", "active") == "active",
                    "источник угрозы должен действовать в текущем бою")
        keys.add(a["key"])
    require(not any(w.get("who") == "shiki" and not w.get("reaction_id") for w in f.get("wounds") or []),
            "при открытии окна не записывай рану Шики от ещё не разрешённой угрозы")
    return {"id": op["id"], "attacks": copy.deepcopy(attacks), "perception": op["perception"],
            "position": op["position"], "window": op["window"], "at": turn["at"], "place": turn["place"]}

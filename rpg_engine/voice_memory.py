"""Deterministic navigation to individual voices and historical episodes.

Only explicit speech attribution is indexed. No guessed speakers, inferred
witnesses, psychology, or new canon. Exact text is verified again at recall.
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import re

from . import history_access, identity, hot, talk
from .episode import ID, ACTOR
from .agent_api import sha_text, dumps

GRAPH = "memory/source-graph.json"
VERB = r"(?:сказал[аи]?|ответил[аи]?|спросил[аи]?|произн[её]с(?:ла|ли)?|прошептал[аи]?|добавил[аи]?|заметил[аи]?|возразил[аи]?|отозвал(?:ся|ась|ись)|проговорил[аи]?|пробормотал[аи]?|крикнул[аи]?|подтвердил[аи]?|повторил[аи]?)"
NAME = r"[А-ЯЁ][а-яё-]+(?:[ \t]+[А-ЯЁ][а-яё-]+){0,2}"
ATTR = re.compile(r"^(?:" + VERB + r"[ \t]+(?P<after>" + NAME +
                  r")|(?P<before>" + NAME + r")[ \t]+" + VERB + r")(?=[\s.,:;!?—–]|$)")
DASH = re.compile(r"^[ \t]*[—–][ \t]+")
TAG = re.compile(r"[ \t]+[—–][ \t]+")
VOICE_QUERY = re.compile(r"голос|манер[а-яё]* речи|как (?:он |она )?(?:говор|разговар|шут|возраж|отвеч)|реплик|диалог|интонац|характер|отношени", re.I)


def explicit(gm):
    """(name, exact speech fragment, exact attribution), not a full speaker parser."""
    for paragraph in re.split(r"\n\s*\n", gm or ""):
        labels = list(talk.LABEL.finditer(paragraph))
        if labels:
            for n, label in enumerate(labels):
                raw = paragraph[label.end():labels[n+1].start() if n+1 < len(labels) else len(paragraph)]
                quote = raw.strip().lstrip("—–- ").strip()
                # Legacy labels without an actual dialogue marker may be document fields.
                if quote and (raw.lstrip().startswith(("—", "–", "-")) or
                              paragraph[:label.start()].rstrip().endswith(("—", "–"))):
                    yield label.group(1).strip().rstrip("\\").strip(), quote, label.group()
            continue
        lead = DASH.match(paragraph)
        if not lead:
            continue
        for split in TAG.finditer(paragraph, lead.end()):
            rest = paragraph[split.end():].lstrip("*_ ")
            attr = ATTR.match(rest)
            if attr:
                quote = paragraph[lead.end():split.start()].strip()
                if quote:
                    yield attr.group("after") or attr.group("before"), quote, attr.group()
                break


def accepted(state, cursor):
    """Use only the last non-retracted edition of each source at this cursor."""
    state = Path(state)
    # Fixtures and early snapshots may not have a TURN; use the same rules.
    versions = history_access.retracted_versions(state)
    rows = {}
    if not cursor or not ID.fullmatch(cursor):
        return rows
    for path in sorted((state / "archive").glob("session-*-turns.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            ident = row.get("id", "")
            if ID.fullmatch(ident) and hot.turn_number(ident) <= hot.turn_number(cursor) and not history_access.is_retracted(row, versions):
                rows[ident] = row
    if (state / "recovery/TURN.json").is_file():
        row = json.loads((state / "recovery/TURN.json").read_text(encoding="utf-8"))
        if row.get("id") == cursor and not history_access.is_retracted(row, versions):
            rows[cursor] = row
    return {i: row for i, row in rows.items()
            if row.get("kind") not in ("ooc", "technical", "void") and isinstance(row.get("gm"), str)}


def collect(state, store, cursor, root=None):
    rows = accepted(state, cursor)
    resolve = talk.Resolver(store)
    rules = identity.active(state, root)
    voices, links = defaultdict(list), defaultdict(dict)
    for ident, row in sorted(rows.items(), key=lambda p: hot.turn_number(p[0])):
        from . import authorial
        gm = authorial.published_scene(row["gm"]) or row["gm"]
        for label, quote, attribution in explicit(gm):
            actor = identity.speech_actor(rules, ident, label, store) or resolve(label, hot.turn_number(ident)[0])
            if not actor or actor not in store or not ACTOR.fullmatch(actor):
                continue
            # A role or pronoun must not become the same person across unrelated episodes.
            if talk.Resolver.role(label) and not identity.speech_actor(rules, ident, label, store):
                if talk._norm(label) not in {talk._norm(store[actor].get("name")), *[talk._norm(a) for a in store[actor].get("aliases", [])]}:
                    continue
            item = {"turn": ident, "at": row.get("at", ""), "quote": quote,
                    "attribution": attribution, "scene_sha256": sha_text(gm)}
            if item not in voices[actor]:
                voices[actor].append(item)
            links[actor][ident] = "explicit_speech"
    for actor, entity in store.items():
        if not ACTOR.fullmatch(actor):
            continue
        for entry in entity.get("history", []):
            ident = entry.get("turn")
            if ident in rows:
                links[actor].setdefault(ident, "registered_episode")
        for ident in entity.get("sources") or []:
            if ident in rows:
                links[actor].setdefault(ident, "recorded_source")
    graph = {"schema": "npr-source-graph/1", "cursor": cursor,
             "sources": len(rows), "actors": {actor: sorted(
                 [{"turn": ident, "relation": relation} for ident, relation in refs.items()],
                 key=lambda row: hot.turn_number(row["turn"])) for actor, refs in sorted(links.items())}}
    return dict(voices), graph


def pages(registry):
    files = {GRAPH: json.dumps(registry["source_graph"], ensure_ascii=False, separators=(",", ":"))+"\n"}
    for actor, entries in registry["voices"].items():
        name = registry["entities"][actor]["name"]
        base = f"memory/npc/{actor}.voice"
        files[base + ".json"] = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))+"\n"
        lines = [f"# {name} — индивидуальная речь", "",
                 "Точные фрагменты сыгранной речи с явным указанием говорящего. Не шаблон для повторения; отсутствие цитаты не означает молчание.", ""]
        for row in entries:
            lines.extend([f"- {row['turn']} · {row['at']}: «{row['quote']}»", ""])
        files[base + ".md"] = "\n".join(lines)
    return files


def links(memory, actors):
    try:
        if not hasattr(memory, "_voice_graph"):
            memory._voice_graph = json.loads((memory.state / GRAPH).read_text(encoding="utf-8"))
        graph = memory._voice_graph
        if graph["schema"] != "npr-source-graph/1" or hot.turn_number(graph["cursor"]) > hot.turn_number(memory.ctx.nxt["cursor"]):
            return {}
        out = {}
        for actor in actors:
            if actor == "shiki":
                continue
            for row in graph["actors"].get(actor, []):
                if hot.turn_number(row["turn"]) <= hot.turn_number(memory.ctx.nxt["cursor"]):
                    out[row["turn"]] = row["relation"]
        return out
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def samples(memory, actor, preferred=(), limit=5):
    """Historical examples spread across time; each quote is checked against the source."""
    if not ACTOR.fullmatch(actor) or actor == "shiki":
        return []
    try:
        entries = json.loads((memory.state / "memory/npc" / (actor + ".voice.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ceiling = hot.turn_number(memory.ctx.nxt["cursor"])
    entries = [r for r in entries if hot.turn_number(r["turn"]) <= ceiling]
    selected = [r for ident in preferred for r in entries if r["turn"] == ident]
    # The latest two and the earliest are useful contrasts, not current personality claims.
    selected += list(reversed(entries[-8:]))[:2] + entries[:1] + list(reversed(entries[-8:]))
    result, seen = [], set()
    for row in selected:
        key = (row["turn"], row["quote"])
        if key in seen:
            continue
        seen.add(key)
        actual = memory.scene(row["turn"])
        gm = (actual or {}).get("gm", "")
        if gm and sha_text(gm) == row["scene_sha256"] and row["quote"] in gm and row["attribution"] in gm:
            result.append(row)
        if len(result) >= limit:
            break
    return result

"""Source-bound corrections of an already authored scene, not literary editing."""
from __future__ import annotations

import re
from .agent_api import require
from .episode import ID
from . import hot, history_access

PAST = re.compile(r"вчера|позавчера|прежде|раньше|недавн|давн[оы]|назад|"
                  r"прошл[а-яё]*|второй день|третий день|нескольк[а-яё]* (?:лет|дней)|"
                  r"письм[а-яё]*|обеща[а-яё]*|прочита[а-яё]*|помнил|помнила|вспомнил|"
                  r"с тех пор|тогда ещё|много лет", re.I)


def plain(value):
    """Readable source excerpts with original strings intact for quote checks."""
    if isinstance(value, dict):
        return "\n".join(f"{key}: {plain(item)}" for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return "\n".join(plain(item) for item in value)
    return "" if value is None else str(value)


def sources(flow, writer_input, memory, gm):
    """Read-only sources at the same predecessor, including the previous room."""
    packet = writer_input["scene_context"]
    literary = writer_input.get("literary_memory") or {}
    before = flow.ctx.world.get("scene") or {}
    actors = list(dict.fromkeys([*writer_input.get("present", []),
                                *before.get("present", [])]))
    catalog = {
        "player": plain({"declaration": writer_input["player"], "units": writer_input["units"],
                         "dialogue": packet.get("dialogue"),
                         "interruption": writer_input.get("interruption_card")}),
        "arbitration": plain({k: v for k, v in packet.items() if k not in ("episode", "history")})
                       + "\n" + writer_input.get("arbiter_context", ""),
        "current_state": plain({"before": flow.ctx.nxt["lag"]["at"],
                                "place_before": flow.ctx.world["cursor"].get("place"),
                                "positions_before": before.get("positions"),
                                "body_before": flow.ctx.episode.body,
                                "inventory": literary.get("inventory"),
                                "confirmed_inventory_changes": writer_input.get("confirmed_inventory_changes")}),
        "hero_canon": plain(literary.get("shiki_portrait")),
        "family": plain(literary.get("family")),
        "corrections": plain(literary.get("relevant_player_corrections")),
    }
    for actor in actors:
        if actor in ("shiki", "player"):
            continue
        card = (literary.get("people") or {}).get(actor) or memory.card(actor, writer_input["player"])
        if card:
            catalog["card:" + actor] = plain({k: v for k, v in card.items()
                    if k not in ("author_only_character", "relationship_to_shiki")})
    episode = flow.ctx.episode
    recent = sorted(episode.records, key=hot.turn_number, reverse=True)[:12]
    primary = set(packet.get("episode", {})) | set(packet.get("history", {})) | set(recent)
    primary.update(i for i in flow.sources if i not in episode.recent)
    primary.update(ID.findall(catalog["corrections"]))
    primary.update(ID.findall(writer_input.get("arbiter_context", "")))
    primary.update(ID.findall(gm))
    fragments = [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", gm)
                 if PAST.search(part)]
    if fragments:
        try:
            recalled = memory.lookup({"query": " ".join(fragments)[:1200],
                                      "turns": [], "actors": actors[:6]})
            primary.update(recalled.get("sources", {}))
            if recalled.get("relevant_player_corrections"):
                catalog["corrections"] += "\n" + plain(recalled["relevant_player_corrections"])
        except (OSError, ValueError, KeyError, TypeError):
            # A missing lookup is not evidence that the author invented a fact.
            pass
    for ident in sorted(primary, key=hot.turn_number):
        row = episode.record(ident) or {}
        if history_access.is_retracted(row, episode.versions):
            continue
        if row.get("kind") in ("ooc", "technical", "void"):
            if row.get("player"):
                catalog[ident] = plain({"at": row.get("at"), "correction": row["player"]})
            continue
        record = memory.scene(ident)
        if record:
            catalog[ident] = plain({"at": record.get("at"), "player": record.get("player"),
                                    "played": record["gm"]})
    return {key: value for key, value in catalog.items() if value.strip()}


def apply(gm, verdict, catalog):
    """Apply non-overlapping exact replacements against the original text only."""
    require(isinstance(verdict, dict) and set(verdict) ==
            {"edits", "refresh_projection", "unresolved"}, "Invalid scene review")
    require(type(verdict["refresh_projection"]) is bool, "Invalid projection review")
    require(isinstance(verdict["edits"], list) and isinstance(verdict["unresolved"], list),
            "Invalid review findings")
    ranges = []
    for finding, is_edit in [(row, True) for row in verdict["edits"]] + [
            (row, False) for row in verdict["unresolved"]]:
        expected = {"old", "source", "evidence", "reason"} | ({"new"} if is_edit else set())
        require(isinstance(finding, dict) and set(finding) == expected
                and all(isinstance(value, str) for value in finding.values()),
                "Malformed review finding")
        old, source, evidence = finding["old"], finding["source"], finding["evidence"]
        require(old.strip() and old != gm and gm.count(old) == 1
                and evidence.strip() and source in catalog and evidence in catalog[source]
                and finding["reason"].strip(), "Unanchored scene correction")
        if is_edit:
            new = finding["new"]
            require(old != new and "**Ход Шики.**" not in old and "**Ход Шики.**" not in new,
                    "Invalid local replacement")
            start = gm.index(old)
            ranges.append((start, start + len(old), new))
    require(not verdict["unresolved"], "Unresolved source contradiction")
    ranges.sort()
    require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), "Overlapping scene corrections")
    edited = gm
    for start, end, new in reversed(ranges):
        edited = edited[:start] + new + edited[end:]
    require(edited.strip() and edited.endswith("**Ход Шики.**") == gm.endswith("**Ход Шики.**"),
            "Review damaged the scene boundary")
    return edited, bool(ranges or verdict["refresh_projection"])

"""Isolated current Shiki turns. Host-owned inputs and unprivileged model calls."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

from . import (canon, capabilities, fight, hot, narrative, overlay, recall_request, will)
from .episode import ACTOR, ID, Episode, public_text, read_pin
from .agent_api import dumps as _json, require as _require


ROOT = Path(__file__).resolve().parents[1]

def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def current(state, receipts=()):
    """One NEXT, exact TURN bytes. Reject a gap or amendment before paid calls."""
    state = Path(state)
    nxt = _read(state / "recovery/NEXT.json")
    raw = (state / hot.TURN_PATH).read_bytes()
    turn = json.loads(raw)
    _require(nxt.get("schema") == "npr-next/1" and not nxt.get("fold_errors")
             and not nxt.get("state_errors") and (nxt.get("lag_status") or {}).get("write_allowed") is not False,
             "Blocked NEXT")
    _require(nxt.get("turn_file") and nxt.get("cursor") and nxt.get("next_id"), "Incomplete NEXT")
    sha = overlay.blob_sha(raw)
    if callable(receipts):
        receipts = (receipts(nxt["cursor"], nxt["turn_file"])
                    if sha != nxt["turn_file"] or nxt["cursor"] != turn["id"] else [])
    if sha != nxt["turn_file"] and not receipts:
        # A single immediate successor is itself a complete chain.
        _require(turn["id"] == nxt["next_id"] and not turn.get("amend"), "TURN changed")
        receipts = [{"turn": turn, "sha": sha}]
    projected = overlay.project(nxt, receipts)
    _require(projected.get("cursor") == turn["id"] and projected.get("turn_file") == sha
             and projected.get("next_id") and (projected.get("lag_status") or {}).get("write_allowed") is not False,
             "Unconfirmed TURN chain")
    local = {row["turn"]["id"]: row["turn"] for row in receipts}
    local[turn["id"]] = turn
    return projected, local


def _arbiter_rules(nxt):
    """Deduplicate by ID without changing original text, order or archive."""
    technical = ("cursor", "next_id", "place", "lag", "directives", "ages", "news_id", "news_offer", "fusion_profile",
                 "must", "offscreen", "due", "dice", "chakra", "capabilities", "medical", "inventory",
                 "fences", "canon", "scene_facts", "state_sources", "reaction_window", "arc", "narrative")
    rules = {key: copy.deepcopy(nxt[key]) for key in technical if key in nxt}
    directives = rules.get("directives") or {}
    ids, values = directives.get("standing_ids", []), directives.get("standing", [])
    if ids and len(ids) == len(values) == len(set(ids)):
        directives["standing"] = dict(zip(directives.pop("standing_ids"), values))
        directives["recent"] = [s for s in directives.get("recent", []) if s not in values]
    return rules


def _story(state, nxt, pins):
    plans = state / "campaigns/shiki/plans"
    result = {}
    master = plans / "ACT2_MASTER_REF.json"
    if master.is_file():
        ref = _read(master)
        result["instructions"] = ref["instruction"]
        for key, source in ref["sources"].items():
            if key == "dramaturgy" and not pins:
                result["optional_dramaturgy_loaded"] = False
                continue
            result[key] = read_pin(state, source, pins)["content"]
    for name in ("NEXT_EVENTS_GM_ONLY.json", "ARC_PRESSURE_MAP_GM_ONLY.json"):
        if (plans / name).is_file():
            result[name] = _read(plans / name)
    label = re.search(r"Акт 2,\s*сессия (\d+)", nxt.get("session_label", ""), re.I)
    if label:
        path = plans.parent / "continuity" / f"ACT_02_SESSION_{int(label[1]):02d}.md"
        if path.is_file():
            result["handoff"] = path.read_text(encoding="utf-8")
    return result


def _chapter(state, nxt, pins, world):
    entry = narrative.load(state)
    expected = narrative.context(entry, world.get("narrative"), nxt["cursor"])
    _require(nxt.get("narrative") == expected, "Chapter mismatch")
    if not expected:
        return None
    source = expected["source"]
    plan = read_pin(state, source, pins)
    _require(hashlib.sha256(plan["content"].encode()).hexdigest() == source["digest"],
             "Chapter digest mismatch")
    return plan


def _rules(world, nxt, player):
    folder = ROOT / "campaigns/shiki"
    profile = "FUSION" if nxt.get("fusion_profile") else "NEMERA"
    registry = capabilities.load(ROOT, "shiki", world)
    combat = bool(nxt.get("reaction_window") or (nxt.get("fight") or {}).get("active")
                  or (world.get("_fight") or {}).get("active"))
    routes = capabilities.for_request(registry, player, scene=nxt.get("scene_context"), active_fight=combat)
    paths = [folder / "RULES.md", folder / "SHIKI.md", folder / f"ref/{profile}.md"]
    paths.extend(ROOT / path for path in routes["read"])
    if "combat" in routes["routes"]:
        paths += [ROOT / "docs/REACTION_WINDOWS.md", folder / "ref/FOES.json"]
    rules = {p.name: p.read_text(encoding="utf-8") for p in dict.fromkeys(paths)}
    return rules, routes["routes"]


def _remember(state, ident):
    _require(re.fullmatch(r"(?:npc|items|places)/[a-zA-Z0-9_-]+(?:\.talk)?", ident), "Invalid card")
    path = state / "memory" / (ident + ".md")
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _active_card(card):
    """Supply complete current sections and source leads, leaving historical prose in the archive."""
    sections = re.split(r"(?m)^(?=## )", card)
    return "".join(part for part in sections if not part.startswith(
        ("## Поправки игрока", "## Разговоры", "## История"))) + "".join(
        part for part in sections if part.startswith("## История"))



class Context:
    """One pinned snapshot. Private material goes only to the designated arbiter."""
    def __init__(self, state, *, pins=None, receipts=(), local_only=False):
        self.state = Path(state)
        self.nxt, local = current(self.state, receipts)
        self.episode = Episode(state, self.nxt, local)
        self.world = hot._read_state(self.state)[0]
        self.brief = _read(self.state / "recovery/GM_BRIEF.json")
        base = (self.nxt.get("lag_status") or {}).get("base", self.nxt["cursor"])
        _require(self.world["cursor"]["id"] == base == self.brief["cursor"]["id"]
                 and not self.brief.get("fold_errors"), "Unconfirmed memory base")
        for ident, turn in local.items():
            if hot.turn_number(ident) > hot.turn_number(base):
                hot._recall_cast(self.state, self.world, turn)
                hot.apply_turn(self.world, turn, narrative_entry=narrative.load(self.state))
        if self.nxt.get("lag_status", {}).get("status") == "projected":
            # Use the confirmed overlay's cursor and consumed resources, never the older NEXT pool.
            pool = fight.dice(self.world)
            self.nxt["dice"] = pool
            self.nxt["lag"]["dice_for"] = self.nxt["next_id"]
            resource = (self.world.get("shiki") or {}).get("chakra")
            if isinstance(resource, dict) and resource.get("at"):
                details = fight.brief(self.world).get("chakra") or {}
                self.nxt["chakra"] = {**resource, **details}
                self.nxt["lag"]["chakra_at"] = resource["at"]
            window = ((self.world.get("_fight") or {}).get("active") or {}).get("reaction_window")
            if window:
                self.nxt["reaction_window"] = window
        from . import inventory
        loadout = inventory.view(self.world)
        if loadout is not None:
            self.nxt["inventory"] = loadout
        shiki = self.world.get("shiki", {})
        self.episode.body = {k: public_text(shiki[k]) for k in ("body", "equipment")
                             if isinstance(shiki.get(k), str) and shiki[k].strip()}
        positions = (self.world.get("scene") or {}).get("positions")
        if isinstance(positions, str) and positions.strip():
            self.episode.body["positions"] = public_text(positions)
        self.plan = _chapter(self.state, self.nxt, pins, self.world)
        self.story = {} if local_only else _story(self.state, self.nxt, pins)
        self.cards = {}
        self.local = local
        self.primary = {}

    def add_sources(self, ids, *, required):
        for ident in ids:
            _require(isinstance(ident, str) and ID.fullmatch(ident)
                     and hot.turn_number(ident) <= hot.turn_number(self.nxt["cursor"]), "Invalid primary ID")
            if ident in self.primary or (not required and ident in self.episode.recent):
                continue
            if ident in self.episode.local:
                self.primary[ident] = self.episode.local[ident]
                continue
            path = self.state / "archive/turns" / ident.split(".")[0] / (ident + ".md")
            if path.is_file():
                raw = path.read_text(encoding="utf-8")
                _require(raw.startswith(f"# Ход \x60{ident}\x60\n"), "Archive ID mismatch")
                self.primary[ident] = raw
            else:
                row = self.episode.record(ident)
                if row:
                    self.primary[ident] = row
                elif required:
                    raise ValueError("Primary source unavailable")

    def lookup(self, request):
        _require(isinstance(request, dict) and set(request) <= {"turns", "cards", "truth", "query", "state"},
                 "Invalid source request")
        self.add_sources(request.get("turns", []), required=True)
        for card in request.get("cards", []):
            value = _remember(self.state, card)
            _require(value, "Card unavailable")
            self.cards[card] = value
        additional = {"truth": {key: self.world["offscreen"]["truth"][key]
                                for key in request.get("truth", [])}}
        fields = request.get("state", [])
        _require(isinstance(fields, list) and set(fields) <= {"body", "things"}, "Unknown state fields")
        additional["state"] = {key: self.world.get(key) for key in fields}
        if request.get("query"):
            additional["recall"] = self.recall(request["query"])
            additional["canon"] = self.canon_for(request["query"])
        return additional

    def recall(self, query):
        if not (self.state / "archive/heuristic-recall/manifest.json").is_file():
            return {"mode": "no index", "hits": []}
        answer = recall_request.ask(ROOT, self.state, query[:recall_request.MAX_LEN])
        self.add_sources([h["id"] for h in answer["hits"] if ID.fullmatch(h["id"])], required=False)
        return answer

    def canon_for(self, query):
        # Selection has a per-fold cache. A read-only turn must not advance it.
        sample = {**self.world, "fold": {}}
        return canon.for_scene(self.state, sample, [{"player": query}], ROOT)

    def payload(self, player):
        nxt, world = self.nxt, self.world
        rules, routes = _rules(world, nxt, player)
        actors = list(nxt.get("present") or (world.get("scene") or {}).get("present") or [])
        private = {}
        sources = list((nxt.get("source_routes") or {}).get("turns", {}))
        sources.extend(ID.findall(_json(nxt.get("scene_facts"))))
        for actor in actors:
            _require(ACTOR.fullmatch(actor), "Invalid actor ID")
            key = "npc/" + actor
            card = _remember(self.state, key)
            if card:
                self.cards[key] = _active_card(card)
            private[actor] = {k: world[k][actor] for k in ("_hides", "_psyche", "_npc_knowledge")
                              if actor in world.get(k, {})}
            person = (nxt.get("present") or {}).get(actor, {})
            for key in ("current_facts", "state_snapshot"):
                sources.extend(ID.findall(_json(person.get(key))))
            sources.extend(ID.findall(_json(person.get("past")))[:3])
        self.add_sources(list(dict.fromkeys(i for i in sources if ID.fullmatch(i))), required=False)
        query = " ".join([player] + [v.get("name", "") for v in (nxt.get("present") or {}).values()])
        recall = self.recall(query)
        offscreen = world.get("offscreen") or {}
        active = _arbiter_rules(nxt)
        match = self.canon_for(player)
        if match:
            old = (active.get("canon") or {}).get("items", [])
            active["canon"] = {**match, "items": list(dict.fromkeys(old + match["items"]))}
        if nxt.get("lag_status"):
            # Never borrow the stale, pre-overlay NEXT roster or retired fight.
            active["confirmed_cast"] = {a: world.get("cast", {}).get(a) for a in actors}
            active["confirmed_fight"] = (world.get("_fight") or {}).get("active")
            active["confirmed_scene"] = world.get("scene")
        story = {key: value for key, value in self.story.items() if key != "dramaturgy"}
        # Future outline stays available to an unresolved chapter, not every exchange.
        if self.plan:
            story.pop("outline", None)
        truth = offscreen.get("truth") or {}
        focus = set(routes) & {"knowledge", "investigation", "lore"}
        truth_keys = list(truth) if focus else []
        agendas = [{"npc": key, "plan": name, **{k: row[k] for k in will.AGENDA_FIELDS if k in row}}
                   for key, name, row, _ in will.agendas(world)]
        return {"player": player, "next": active, "rules": rules, "routes": routes,
                "story": story, "chapter": json.loads(self.plan["content"]) if self.plan else None,
                "world": {k: world.get(k) for k in ("_plot", "threads", "injuries", "shiki")},
                "clocks": offscreen.get("clocks"), "agendas": agendas, "truth_keys": truth_keys,
                "actors": private, "cards": self.cards, "primary": self.primary,
                "episode": self.episode.recent, "recall": recall,
                "brief_at_base": {k: self.brief.get(k) for k in ("agendas", "plot", "world", "continuity")}
                if not nxt.get("lag_status") else None}

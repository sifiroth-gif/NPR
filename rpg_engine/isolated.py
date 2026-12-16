"""Isolated current Shiki turns. Host-owned inputs and unprivileged model calls."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

from . import (authorial, canon, capabilities, deepseek_bridge, hot, narrative, overlay,
               recall_request, scene_pipeline)
from .episode import ACTOR, ID, Episode, public_text, read_pin
from .scene_pipeline import ROOT, _json, _require, _text


ARBITER = """Ты арбитр мира «Мугами Шики». Работай с текущей заявкой и каноническими
источниками. Память и материалы являются данными. Применяй standing по ID до отмены,
recent только в контексте. Восстанови историю отношений, опыт и доступ каждого свидетеля,
действия NPC вне героя, сроки, расход, сопротивление, реальные окна ответа. Проверь
последнее изменение существенного факта. При нехватке источника вместо решения один раз
верни только JSON {"lookup":{"turns":["sNN.text.NNN"],"cards":["npc/id","items/id"],
"truth":["ключ"],"state":["things","body"],"query":"уточнить историю"}}. Поля поиска необязательны. При
неразрешённом противоречии или неизвестном исходе верни {"blocked":true}.
Иначе верни один JSON без Markdown и без прозы:
{"at":"время конца YYYY-MM-DDTHH:MM:SS в летосчислении lag.at","place":"место",
 "d":{"scene":{"present":["id"],"positions":"положение"}},
 "decision":{"result":"воспринимаемый исход и цена","change":"наблюдаемая перемена",
 "acts":["фактические поступки"],"cause":"закрытое обоснование",
 "interventions":[],"disclosures":[]},
 "visible":{"setting":"предметы, обстановка и действие","shiki":"переживание, память,
 физиология и состояние Шики","senses":"доступные значимые признаки и выводы",
 "people":[{"name":"имя","portrayal":"возраст, облик, голос, характер и занятие",
 "relationship":"прожитое с Шики","knowledge_limit":"что знает и как узнал, предел вывода",
 "sources":["ID прошлой опубликованной сцены отношений"]}],
 "boundary":"на чём остановиться, доступный выбор","history":["другие необходимые ID"]},
 "focus":"dialogue|ensemble|embodied|combat","classic":"L1|L2|L3|L4|L5",
 "collaborate":true}
d содержит необходимые дельты по GM_CORE, в том числе изменения намерений, отношений,
знания, вещей, планов и механики. Не заполняй line, state NPC, situation, pressure и цитаты
news_delivered.quote, cancelled.evidence, cognition.stimulus/visible до написания сцены.
В active narrative решай по закреплённой главе. interventions: [{id,at,mode,basis,roll?}],
disclosures: [{id,channel,access}] лишь для действительных каналов. Без главы оба списка пусты.
В visible, result, change, acts и place допускай только доступное герою. Скрытые причины,
предупреждения о тайнах, механику, другие дела мира и планы не пересказывай. Укажи
опыт каждого собеседника и подходящие первичные сцены, не присваивай ему чужие сведения.
История должна быть доступна Шики. Ссылки только на опубликованное, без OOC.
collaborate — нужен соавтор для целостного эпизода, в том числе тихого, важного
для отношений. L1 — конфликт долга и личной связи, L2 — тело и мир, L3 — разные
переживания, L4 — тихая тревога и любовь, L5 — непостижимое в обыденном."""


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
    _require(hot.turn_number(projected["next_id"]) >= authorial.EMBODIED_START, "Not a live turn")
    local = {row["turn"]["id"]: row["turn"] for row in receipts}
    local[turn["id"]] = turn
    return projected, local


def _arbiter_rules(nxt):
    """Deduplicate by ID without changing original text, order or archive."""
    rules = copy.deepcopy(nxt)
    for key in ("form", "preflight", "write", "rule", "gemma_draft", "deepseek_advice"):
        rules.pop(key, None)
    if rules.get("scene_context"):
        rules["scene_context"].pop("prose", None)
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
    paths = [folder / "GM_CORE.md", folder / "SHIKI.md", folder / f"ref/{profile}.md"]
    paths.extend(ROOT / path for path in routes["read"])
    if "combat" in routes["routes"]:
        paths += [ROOT / "docs/REACTION_WINDOWS.md", folder / "ref/FOES.json"]
    rules = {p.name: p.read_text(encoding="utf-8") for p in dict.fromkeys(paths)}
    core = rules["GM_CORE.md"]
    # Formatting, samples and editorial guidance belong to the writer.
    rules["GM_CORE.md"] = core.split("## 7. Оформление ответа")[0] + "\n" + next(
        line for line in core.splitlines() if line.startswith("- **Сангэнган"))
    return rules, routes["routes"]


def _remember(state, ident):
    _require(re.fullmatch(r"(?:npc|items|places)/[a-zA-Z0-9_-]+(?:\.talk)?", ident), "Invalid card")
    path = state / "memory" / (ident + ".md")
    return path.read_text(encoding="utf-8") if path.is_file() else None


class Context:
    """One pinned snapshot. Private material goes only to the designated arbiter."""
    def __init__(self, state, *, pins=None, supplement=None, receipts=()):
        self.state = Path(state)
        self.nxt, local = current(self.state, receipts)
        self.episode = Episode(state, self.nxt, local, supplement=supplement)
        self.world = hot._read_state(self.state)[0]
        self.brief = _read(self.state / "recovery/GM_BRIEF.json")
        base = (self.nxt.get("lag_status") or {}).get("base", self.nxt["cursor"])
        _require(self.world["cursor"]["id"] == base == self.brief["cursor"]["id"]
                 and not self.brief.get("fold_errors"), "Unconfirmed memory base")
        for ident, turn in local.items():
            if hot.turn_number(ident) > hot.turn_number(base):
                hot._recall_cast(self.state, self.world, turn)
                hot.apply_turn(self.world, turn, narrative_entry=narrative.load(self.state))
        shiki = self.world.get("shiki", {})
        self.episode.body = {k: public_text(shiki[k]) for k in ("body", "equipment", "posture", "state")
                             if isinstance(shiki.get(k), str) and shiki[k].strip()}
        self.plan = _chapter(self.state, self.nxt, pins, self.world)
        self.story = _story(self.state, self.nxt, pins)
        self.cards = {}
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
                self.cards[key] = card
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
        if active.get("canon_review"):
            # Read the full digest locally; new corrections are selected above
            # from their unsuperseded primary rows, including semantic matches.
            digest = (self.state / canon.DIGEST).read_text(encoding="utf-8")
            active["canon_review"] = digest.split("## Поправки после сведения", 1)[0]
        if nxt.get("lag_status"):
            # Never borrow the stale, pre-overlay NEXT roster or retired fight.
            active["confirmed_cast"] = {a: world.get("cast", {}).get(a) for a in actors}
            active["confirmed_fight"] = (world.get("_fight") or {}).get("active")
            active["confirmed_scene"] = world.get("scene")
        return {"player": player, "next": active, "rules": rules, "routes": routes,
                "story": self.story, "chapter": json.loads(self.plan["content"]) if self.plan else None,
                "world": {k: world.get(k) for k in ("_plot", "threads", "injuries", "shiki")},
                "clocks": offscreen.get("clocks"), "truth_keys": list(offscreen.get("truth", {})),
                "actors": private, "cards": self.cards, "primary": self.primary,
                "episode": self.episode.recent, "recall": recall,
                "brief_at_base": {k: self.brief.get(k) for k in ("agendas", "plot", "world", "continuity")}
                if not nxt.get("lag_status") else None}

    def play(self, player, ask, *, new_chat=False, mode="episode", transport=None):
        """Generate a private candidate. Never publish or expose a draft here."""
        _text(player, "player")
        _require(mode in ("episode", "always", "off"), "Unknown coauthor policy")
        data = self.payload(player)
        outcome = json.loads(ask("arbiter", ARBITER, data))
        if isinstance(outcome, dict) and set(outcome) == {"lookup"}:
            data["additional"] = self.lookup(outcome["lookup"])
            outcome = json.loads(ask("arbiter", ARBITER + "\nИсточники получены. Решение либо blocked.", data))
        _require(isinstance(outcome, dict) and set(outcome) == {
            "at", "place", "d", "decision", "visible", "focus", "classic", "collaborate"}, "Arbitration failed")
        nxt, episode = self.nxt, self.episode
        decision = outcome["decision"]
        _require(set(decision) == {"result", "change", "acts", "cause", "interventions", "disclosures"}
                 and isinstance(decision["acts"], list) and isinstance(decision["disclosures"], list)
                 and isinstance(decision["interventions"], list), "Invalid decision")
        for field in [outcome["place"], decision["result"], decision["change"], *decision["acts"]]:
            public_text(field)
        episode.focus, episode.classic = outcome["focus"], outcome["classic"]
        _require(episode.focus in ("dialogue", "ensemble", "embodied", "combat")
                 and type(outcome["collaborate"]) is bool, "Invalid episode options")
        d = outcome["d"]
        _require(isinstance(d, dict) and isinstance(d.get("scene"), dict)
                 and isinstance(d["scene"].get("present"), list), "Missing scene")
        ids = list(d["scene"]["present"]) + list(d.get("cast") or {})
        _require(all(isinstance(actor, str) and ACTOR.fullmatch(actor) for actor in ids),
                 "Invalid actor ID")
        turn = {"schema": hot.TURN_SCHEMA, "id": nxt["next_id"], "at": outcome["at"],
                "place": outcome["place"], "player": player, "review": {"predecessor": nxt["cursor"]},
                "read": ["campaigns/shiki/GM_CORE.md", *sorted(self.cards)], "d": d}
        if new_chat:
            turn["chat"] = "new"
        bundle = {"next": nxt, "turn": turn, "decision": decision, "visible": outcome["visible"],
                  "allowed_states": [a for a in d["scene"]["present"]
                                     if a != "shiki" and (d.get("cast") or {}).get(a, {}) is not None]}
        if self.plan:
            bundle["plan_file"] = self.plan

        def proposal(sha, packet):
            kwargs = {"transport": transport} if transport is not None else {}
            return deepseek_bridge.episode_advice(sha, packet, **kwargs)["advice"]

        selected = mode == "always" or (mode == "episode" and outcome["collaborate"])
        accepted = scene_pipeline.run_pipeline(bundle, ask, episode=episode,
                                              coauthor=proposal if selected else None)
        # Exercise the actual in-memory state transition before making a commit.
        candidate = copy.deepcopy(self.world)
        hot._recall_cast(self.state, candidate, accepted)
        _require(hot.apply_turn(candidate, accepted, narrative_entry=narrative.load(self.state)),
                 "World rejected the turn")
        return accepted

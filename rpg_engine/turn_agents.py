"""One split-phase turn: recall, chat arbitration, literary generation, saving."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from time import monotonic

from . import (agency, agent_memory, agent_prompts as prompts, chapter_bridge, fight,
               hot, live_scene, memory_guard, narrative, player_gate, preflight, reactions, will)
from .agent_api import DEEPSEEK, PROJECTION_FIELDS, ProviderUnavailable, _arbitration_data, _delta, require, sha_text
from .episode import ACTOR, ID, public_text
from .agent_network import Network
from . import inventory, scheduler

TECHNICAL_CHECKS = {"contradiction", "things", "dice", "chakra", "body", "reaction"}
MECHANICAL_FIELDS = {"fight", "rolls", "chakra", "heal", "body_status", "pact_events", "clocks",
                     "world_reviewed", "truth", "must_done", "news_delivered"}
ROOT = Path(__file__).resolve().parents[1]
ROLES = {"arbiter": "GPT", "writer": "GPT", "keeper": "GPT"}


class NeedsArbitration(ValueError):
    """The one-step route cannot settle a mechanical or scheduled world event."""
    def __init__(self, message, dispatch=None):
        super().__init__(message)
        self.dispatch = dispatch


class DraftAvailable(Exception):
    """The writer finished. A technical fault must not discard the prose."""
    def __init__(self, gm, phase="journal"):
        self.gm, self.phase = gm, phase
        super().__init__(phase)


class ReviewDraft(DraftAvailable):
    """An authored scene awaiting factual review or refreshed memory; do not regenerate."""
    def __init__(self, gm, projection, writer_input):
        super().__init__(gm, "scene_review")
        self.projection = projection
        self.writer_input = writer_input


def _text(value, label, maximum=None):
    require(isinstance(value, str) and value.strip()
            and (maximum is None or len(value) <= maximum), "Invalid " + label)
    return value


def _memory_sources(ctx, ids=None):
    if ids is None:
        ids = dict.fromkeys([*ctx.episode.recent, *ctx.primary])
    full = {}
    from . import history_access
    versions = ctx.episode.versions
    for ident in ids:
        row = ctx.episode.record(ident) or {}
        if history_access.is_retracted(row, versions):
            continue
        if row.get("kind") in ("ooc", "technical", "void"):
            # A correction from the player remains authoritative, even on an OOC turn.
            if row.get("player"):
                full[ident] = {"player": row["player"], "kind": row["kind"], "at": row.get("at")}
            continue
        try:
            scene = ctx.episode.scene(ident)
        except ValueError:
            continue
        full[ident] = {"player": row.get("player"), "gm": scene, "at": row.get("at")}
    return full


def _scene_hashes(ctx, sources):
    hashes = {}
    for ident, record in sources.items():
        row = ctx.episode.record(ident) or {}
        text = row.get("gm") or record.get("gm") or record.get("player")
        if text:
            hashes[ident] = sha_text(text)
    return hashes


def _evidence_slots(turn, locked):
    """Only existing game mechanics that require a source channel use literal text."""
    for row in locked["observations"]:
        yield row["id"], row["content"], None, None
    d = turn["d"]
    for row in d.get("news_delivered") or []:
        yield "news/" + row["id"], row["channel"], row, "quote"
    resolution = (((d.get("fight") or {}).get("reaction") or {}).get("resolve") or {})
    for row in resolution.get("cancelled") or []:
        yield "cancel/" + row["attack"], row["reason"], row, "evidence"
    for actor, row in (d.get("cognition") or {}).items():
        yield "stimulus/" + actor, "source for " + actor, row, "stimulus"
        if row.get("affect") != "none":
            yield "visible/" + actor, "observed response of " + actor, row, "visible"


def _patch(d, patch):
    require(isinstance(patch, dict), "Invalid technical extraction delta")
    # A memory projection cannot rewrite fixed mechanical outcomes.
    for key in PROJECTION_FIELDS:
        if key not in patch:
            continue
        value = patch[key]
        if key == "cast" and isinstance(value, dict):
            # New knowledge is written through source-bound events.
            value = {actor: {k: v for k, v in card.items() if k != "knows+"}
                     if isinstance(card, dict) else card for actor, card in value.items()}
        if isinstance(value, dict) and isinstance(d.get(key), dict):
            _patch_fields(d[key], value)
        else:
            d[key] = value


def _patch_fields(target, patch):
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _patch_fields(target[key], value)
        else:
            target[key] = value


def _pool(d, nxt, world):
    """Consume prepared dice in order and calculate the declared band outcome."""
    rows = (d.get("rolls") or []) + ((d.get("fight") or {}).get("rolls") or [])
    pool = nxt.get("dice") or []
    require(len(rows) <= len(pool) and (not rows or nxt.get("lag", {}).get("dice_for") == nxt["next_id"]),
            "Missing dice for this turn")
    if not rows:
        return
    frame = copy.deepcopy(world)
    changes = d.get("fight") or {}
    battle = frame.setdefault("_fight", {})
    active = battle["active"] = battle.get("active") or {}
    if changes.get("start"):
        active.clear()
    foes = active.setdefault("foes", {})
    for ident, patch in (changes.get("foes") or {}).items():
        card = foes.setdefault(ident, {"status": fight.ACTIVE})
        card.update(patch)
        fight._canonize(ident, card, nxt["next_id"], [])
    for row, value in zip(rows, pool):
        supplied_value = row.get("value", value)
        row["value"] = value
        require(supplied_value == value, "Incorrect supplied die; recompute before prose")
        if row.get("kind") == "world":
            result = fight.world_outcome(row, value)
            require(row.get("result", result) == result, "Wrong declared world outcome")
            row["result"] = result
            continue
        resolved = fight.resolve(frame, row)
        require(resolved is not None, "Unresolved combat participant")
        legal = resolved["band"]
        band = fight._declared(row.get("band")) or legal
        margin = 1 if row.get("random") else 0
        require(min(band) >= min(legal) - margin and max(band) <= max(legal) + margin, "Invalid combat band")
        require(min(band) != 1 or row.get("risk"), "Severe risk must be determined before rolling")
        result = fight.from_band(band, value)
        require(row.get("cat", result) == result, "Wrong declared combat outcome")
        row["cat"] = result


class Turn:
    def __init__(self, context, models, player, *, new_chat=False, emit=None, legacy_keeper=False):
        self.ctx, self.models = context, models
        # The old three-role pipeline is retained only for archival regression replay.
        self.legacy_keeper = legacy_keeper
        self.emit = emit
        self.player = _text(player, "player", 30000)
        require(type(new_chat) is bool, "Invalid chat marker")
        self.new_chat = new_chat
        self.data = self.memory = self.outcome = self.locked = None
        self.sources = {}
        self.revised = False

    def _time(self, label, start, **fields):
        if self.emit:
            self.emit({"stage": label, "seconds": round(monotonic() - start, 3), **fields})

    def _recall(self):
        start = monotonic()
        data = self.ctx.payload(self.player)
        self.sources = _memory_sources(self.ctx)
        actors = set((self.ctx.world.get("scene") or {}).get("present", ()))
        actors.update(actor.removeprefix("npc/") for actor in data["cards"])
        from .writer_memory import WriterMemory
        shared = WriterMemory(self.ctx, self.sources).shared(sorted(actors), self.player)
        self.sources.update(shared["sources"])
        projected = agent_memory.candidates(self.ctx.state, actors, set(self.sources), self.ctx.local,
            cursor=self.ctx.nxt["cursor"], limit=None)
        # Verify before applying the 24-entry limit.
        def resolve(ident):
            record = self.sources.get(ident) or _memory_sources(self.ctx, [ident]).get(ident)
            if record:
                digest = _scene_hashes(self.ctx, {ident: record}).get(ident)
                if digest:
                    return digest, record
            return None
        projected, verified_sources = agent_memory.verified_candidates(projected, resolve)
        self.sources.update(verified_sources)
        from .writer_memory import corrections, relevant_rulings
        # A question about a corrected incident warrants the actual exchange,
        # even if a short query or E5 omitted the decisive turn.
        focus = relevant_rulings(self.ctx.nxt["cursor"], (), self.player, ())
        anchors = list(dict.fromkeys(i for rule in focus for i in rule["source_turns"]))
        self.sources.update(_memory_sources(self.ctx, [i for i in anchors if i not in self.sources]))
        request = {"current": data["next"], "cards": data["cards"], "retrieval": data["recall"],
                   "memory_candidates": projected, "sources": self.sources,
                   "player_corrections": corrections(self.ctx.nxt["cursor"], data["cards"],
                                                     self.player, self.sources),
                   "pending_input": {"actor": "shiki", "status": "not_yet_played",
                                     "units": player_gate.units(self.player), "raw": self.player}}
        self._time("retrieval", start, sources=len(self.sources),
                   semantic=any("смысл" in row.get("how", "") for row in data["recall"].get("hits", [])))
        network = Network(self.ctx, self.models, self.sources)
        answer = self.models.call("keeper", "recall", prompts.RECALL, request,
                                  peer_lookup=lambda question: network.ask("keeper", question))
        require(isinstance(answer.get("facts"), list), "Keeper did not return sourced facts")
        evidence_start = monotonic()
        self.memory = []
        for row in answer["facts"]:
            try:
                self.memory.append(agent_memory.grounded_recall(row, self.sources))
            except (ValueError, KeyError, TypeError, AttributeError):
                # Discard the unsupported reading, not the primary source.
                continue
        self._time("keeper_evidence", evidence_start, supported=len(self.memory),
                   unverified=len(answer["facts"]) - len(self.memory))
        # Select complete primary scenes for the chat. The sealed snapshot still
        # owns private state, the chapter and the deterministic counters.
        selected = list(dict.fromkeys(i for row in self.memory for i in row["sources"]))
        recent = list(self.ctx.episode.recent)[-2:]
        # Keep whole records, prioritizing the current exchange and changes selected
        # by the keeper. The arbiter can dereference all additional source IDs.
        selected = list(dict.fromkeys([*recent, *anchors, *shared["sources"], *[i for i in selected if i not in recent][:4]]))
        self.data = {"question_for_gpt": answer.get("question_for_gpt", ""),
                     "player_corrections": request["player_corrections"],
                     "sources": {i: self.sources[i] for i in selected if i in self.sources}}

    def prepare(self, until=None, *, recall="keeper"):
        require(self.data is None, "Turn already prepared")
        require(recall in ("keeper", "local"), "Unknown recall mode")
        if recall == "keeper" and self.legacy_keeper:
            self._recall()
        else:
            # GPT has already verified the historical basis for this mechanical decision.
            start = monotonic()
            self.sources = _memory_sources(self.ctx)
            self.memory = []
            recent = list(self.ctx.episode.recent)[-2:]
            from .writer_memory import WriterMemory
            shared = WriterMemory(self.ctx, self.sources).shared(
                (self.ctx.world.get("scene") or {}).get("present", []), self.player)
            selected = list(dict.fromkeys([*recent, *shared["sources"]]))
            self.data = {"sources": {i: self.sources[i] for i in selected if i in self.sources},
                         "player_corrections": shared.get("relevant_player_corrections", [])}
            self._time("retrieval", start, sources=len(selected), semantic=any(
                "semantic" in reasons for reasons in shared.get("navigation", {}).values()))
        event_window = None
        if until is not None:
            event_window = scheduler.dispatch(self.ctx.world, self.ctx.plan, self.ctx.nxt, until)
            self.data["planned_until"] = until
        nxt = self.ctx.nxt
        scene = self.ctx.world.get("scene") or {}
        from .writer_memory import WriterMemory
        from . import literary_gm
        story = literary_gm.compose(self.ctx.world, nxt, self.ctx.episode, player=self.player)
        # Actual solo prepare route: only accepted scene material here.
        # The player's proposed actions have not yet been arbitrated.
        from . import author_context
        cast = self.ctx.world.get("cast") or {}
        people = {i: {"name": cast[i].get("name", "")} for i in scene.get("present", [])
                  if i in cast and isinstance(cast[i], dict)}
        previous = (self.sources.get(nxt["cursor"]) or {}).get("gm")
        author_scene = {"place": nxt["place"], "setting": scene.get("situation") or "",
                        "preceding_scene": {"turn": nxt["cursor"], "text": previous or "",
                                            "relation": "same_scene"}}
        author = author_context.for_scene(ROOT, cursor=nxt["cursor"],
                                          scene=author_scene, people=people)
        return {"roles": ROLES, "cursor": nxt["cursor"], "next_id": nxt["next_id"],
                "author_perspective": author,
                **({"story": story} if story else {}),
                "at": nxt["lag"]["at"], "place": nxt["place"], "present": scene.get("present", []),
                "continuity": self.ctx.episode.body,
                "scene": self.ctx.nxt.get("scene_context"),
                "memory": self.memory,
                **({"echo": echo} if (echo := WriterMemory(self.ctx, self.sources).echo()) else {}),
                "question_for_gpt": self.data.get("question_for_gpt", ""),
                "player_corrections": self.data.get("player_corrections", []),
                **({"event_window": event_window} if event_window is not None else {}),
                "sources": {i: row["gm"] for i, row in self.data["sources"].items() if row.get("gm")},
                "finish_input": "arbitration", "arbitration_format": {
                    "at": "YYYY-MM-DDTHH:MM:SS", "place": "место",
                    "d": {"scene": {"present": ["npc_id"], "positions": "позиции"}},
                    "visible": {"outcome": "наблюдаемый исход", "author_context": "контекст"},
                    "optional": ["decision", "suggestion", "interruption", "event_background"]},
                "arbitration_rules": prompts.ARBITRATE}

    def prepare_dialogue(self, at, *, place=None, scene=None, chakra_spend=None, shiki_body=None, inventory_changes=None):
        """A routine scene uses confirmed state, not three remote model calls.

        The author selects this route only for an unambiguous ordinary action.
        Only unattended plans already decided by the world may run in the background.
        """
        require(self.outcome is None, "Turn already prepared")
        nxt, world = self.ctx.nxt, self.ctx.world
        present = list((world.get("scene") or {}).get("present") or [])
        event_window = scheduler.window(nxt["lag"]["at"], at)
        cards = scheduler.world_cards(world, nxt["lag"]["at"], at)
        if (nxt.get("must") or nxt.get("must_pending")
                or nxt.get("reaction_window") or (world.get("_fight") or {}).get("active")):
            raise NeedsArbitration("Use prepare for mechanical or scheduled events",
                                   {**event_window, "cards": cards})
        current_scene = world.get("scene") or {}
        self.sources = _memory_sources(self.ctx)
        self.data, self.memory = {"sources": self.sources}, []
        # GPT may confirm a mundane movement and repair a stale scene anchor
        # without an extra model call; these are arbiter facts, not prose rules.
        anchor = {"present": present,
                  "positions": current_scene.get("positions") or "Текущее положение сохраняется."}
        if scene is not None:
            require(isinstance(scene, dict) and set(scene) <= {"present", "positions"}, "Invalid scene anchor")
            if "present" in scene:
                require(isinstance(scene["present"], list) and all(isinstance(actor, str) and ACTOR.fullmatch(actor) for actor in scene["present"]), "Invalid scene roster")
            if "positions" in scene:
                require(isinstance(scene["positions"], str) and scene["positions"].strip(), "Invalid positions")
            anchor.update(scene)
        # An independently resolved grace expiry is safe during an ordinary
        # movement too, provided neither endpoint contains its actor. Include
        # newly present actors when looking for already overdue agendas.
        cards = scheduler.world_cards(world, nxt["lag"]["at"], at, additional_present=anchor["present"])
        background = scheduler.routine_background(
            world, nxt["lag"]["at"], at, cards, anchor["present"],
            hot._always_present(self.ctx.state) if cards else ())
        if background is None:
            raise NeedsArbitration("Scheduled events require arbitration",
                                   {**event_window, "cards": cards})
        proposal = {"at": at, "place": public_text(place) if place else world["cursor"]["place"],
                    "d": {"scene": anchor}}
        if background:
            proposal["background"] = background
        if chakra_spend is not None:
            require(isinstance(chakra_spend, list) and all(isinstance(row, dict) for row in chakra_spend),
                    "Invalid confirmed routine expenditure")
            proposal["d"]["chakra"] = {"spend": copy.deepcopy(chakra_spend)}
        if shiki_body is not None:
            proposal["confirmed_body"] = public_text(shiki_body)
        changes = inventory.confirmed(inventory_changes)
        if changes:
            proposal["d"]["things"] = changes
        decision = {"result": "Обычное взаимодействие", "change": "Продолжение текущей сцены",
                    "acts": [], "cause": "Подтверждённое положение и заявка игрока",
                    "interventions": [], "disclosures": []}
        locked = chapter_bridge.lock(self.ctx.plan, nxt, self._base_turn(proposal), decision, probe=True)
        receipt = locked["receipt"] or {}
        if locked.get("events") or receipt.get("marks") or receipt.get("closed") or receipt.get("skip"):
            raise NeedsArbitration("The chapter needs its normal arbitration",
                                   {**event_window, "cards": scheduler.actual_chapter(locked)})
        self.outcome, self.locked = proposal, locked
        return proposal

    def revise(self, answer):
        require(not self.revised, "An arbitration revision is already used")
        packet = self.arbitrate(answer)
        self.revised = True
        return packet

    def arbitrate(self, answer):
        """Lock GPT's decision with the same mechanics and chapter checks."""
        nxt = self.ctx.nxt
        require(self.data is not None and isinstance(answer, dict), "Expected GPT arbitration")
        answer = copy.deepcopy(answer)
        if "status" in answer:
            answer = _arbitration_data(answer)
        mandatory = {"at", "place", "d", "visible"}
        if answer.get("blocked") is True:
            raise ValueError("Arbitration found no grounded outcome: " + str(answer.get("reason", ""))[:180])
        require(mandatory <= answer.keys(), "Arbitration omitted fields: " + ",".join(sorted(mandatory - answer.keys())))
        answer = {key: value for key, value in answer.items() if key in mandatory | {"suggestion", "decision", "interventions", "disclosures", "interruption", "event_background"}}
        answer.setdefault("suggestion", "")
        require(hot.parse_at(answer["at"]) >= hot.parse_at(nxt["lag"]["at"]), "Backdated proposal")
        d = answer["d"]
        require(isinstance(d, dict) and isinstance(d.get("scene"), dict)
                and isinstance(d["scene"].get("present"), list), "Missing scene roster")
        require(all(isinstance(actor, str) and ACTOR.fullmatch(actor) for actor in
                    [*d["scene"]["present"], *(d.get("cast") or {})]), "Invalid actor ID")
        raw_visible = answer["visible"]
        require(isinstance(raw_visible, dict), "Missing perceivable context")
        author_context = raw_visible.get("author_context", "")
        if author_context:
            author_context = public_text(author_context)
        decision = answer.get("decision") or {}
        require(isinstance(decision, dict), "Missing causal decision")
        physical = bool(d.get("rolls") or d.get("chakra") or d.get("heal") or
                        (d.get("fight") or {}).get("wounds") or (d.get("fight") or {}).get("rolls"))
        outcome = decision.get("result") or raw_visible.get("outcome") or raw_visible.get("result")
        require(outcome or not physical, "A mechanical proposal must state its observed outcome")
        setting = raw_visible.get("setting") or answer["place"]
        decision = {
            "result": outcome or setting,
            "change": decision.get("change") or raw_visible.get("change") or setting,
            "acts": decision.get("acts") or raw_visible.get("acts") or [],
            "cause": decision.get("cause") or "Текущая сцена и актуальные условия.",
            "interventions": decision.get("interventions", answer.get("interventions", [])),
            "disclosures": decision.get("disclosures", answer.get("disclosures", [])),
        }
        answer["decision"] = decision
        state_body = self.ctx.episode.body
        answer["visible"] = {
            "setting": setting, "shiki": " ".join(v for k, v in state_body.items() if k != "positions") or "Состояние продолжается.",
            "senses": "Обстановка доступна восприятию Шики.", "people": [], "history": [],
            "boundary": "Ближайшая естественная граница сцены.",
        } | {key: value for key, value in raw_visible.items() if value}
        require(all(isinstance(decision[key], list) for key in ("acts", "interventions", "disclosures")),
                "Invalid decisions")
        _pool(d, nxt, self.ctx.world)
        turn = self._base_turn(answer)
        decision = chapter_bridge.clean_proposal(self.ctx.plan, nxt, decision)
        answer["decision"] = decision
        locked = chapter_bridge.lock(self.ctx.plan, nxt, turn, decision)
        cards = scheduler.world_cards(self.ctx.world, nxt["lag"]["at"], answer["at"]) + scheduler.actual_chapter(locked)
        interruption = scheduler.confirm(self.player, nxt["lag"]["at"], answer["at"],
                                         self.data.get("planned_until"), cards,
                                         answer.get("interruption"), answer.get("event_background"))
        if interruption:
            public_text(interruption["visible"])
            answer["interruption_card"] = interruption
        # Verify a proposed reaction before giving the writer an attack outcome.
        self._preview_reaction(turn)
        visible = self.ctx.episode.visible(answer["visible"])
        if author_context:
            visible["author_context"] = author_context
        suggestion = answer["suggestion"]
        visible.update({"place": public_text(answer["place"]), "time": hot.heading(answer["at"]),
                        "outcome": public_text(decision["result"]), "change": public_text(decision["change"]),
                        "acts": [public_text(value) for value in decision["acts"]],
                        "suggestion": {"actor": suggestion["actor"],
                                       "initiative": public_text(suggestion["initiative"])}
                        if isinstance(suggestion, dict) and suggestion.get("actor") not in (None, "", "shiki", "player")
                        and suggestion.get("initiative") else None,
                        "observations": locked["observations"]})
        reaction = (d.get("fight") or {}).get("reaction") or {}
        opening = reaction.get("open")
        if opening:
            visible["reaction"] = {key: public_text(opening[key]) for key in ("perception", "position", "window")}
            visible["reaction"]["threats"] = [public_text(row["threat"]) for row in opening["attacks"]]
            visible["reaction"]["status"] = "Последнее мгновение — начало атаки противника. Удар ещё в пути. Игрок решит, как ответить. Попадание и промах пока неизвестны."
        if reaction.get("resolve"):
            previous = nxt["reaction_window"]
            visible["responding_to"] = {
                "position": public_text(previous["position"]),
                "perception": public_text(previous["perception"]),
                "threats": [public_text(a["threat"]) for a in previous["attacks"]]}
        from . import bands
        results = [{"actor": roll["by"], "result": bands.CATEGORIES[roll["cat"]],
                    "effect": bands.MEANING[roll["cat"]]}
                   for roll in (d.get("fight") or {}).get("rolls", [])
                   if roll.get("kind") != "world" and roll.get("by") in ("shiki", *d["scene"]["present"])
                   and roll.get("cat") in bands.CATEGORIES]
        if results:
            visible["combat_results"] = results
        # The target, haemostasis and residual deficit are separate facts.
        # Do not expose hidden injuries or infer a diagnosis from a symptom.
        if d.get("heal"):
            care = []
            for step in d["heal"]:
                if not isinstance(step, dict) or step.get("who") not in ("shiki", *d["scene"]["present"]):
                    continue
                result = {"patient": step["who"]}
                if step.get("where"):
                    result["site"] = public_text(step["where"])
                after = {}
                if step.get("stop") is True:
                    after["bleeding_stopped"] = True
                    # The target of a confirmed local haemostasis can be
                    # described before treatment. Other wounds stay private.
                    matches = [w for w in (self.ctx.world.get("injuries") or {}).get(step["who"], ())
                               if step.get("where") and w.get("where") == step["where"] and not w.get("healed")
                               and (not step.get("injury_turn") or step["injury_turn"] == w.get("turn"))]
                    if len(matches) == 1 and matches[0].get("bleed") is True:
                        result["before_treatment"] = {"bleeding": True}
                        result["cause"] = "В начале помощи кровь ещё идёт. Кровотечение останавливает проводимое сейчас лечение."
                residual = step.get("residual") or {}
                if isinstance(residual, dict) and residual.get("lost"):
                    after["remaining_impairment"] = public_text(residual["lost"])
                if after:
                    result["after_treatment"] = after
                care.append(result)
            if care:
                visible["treatment"] = care
                visible["boundary"] = ("Предел осмотра и лечения задан в outcome и treatment. "
                                       "Симптом сам по себе не устанавливает причину или новое повреждение. "
                                       + visible["boundary"])
        self.outcome, self.locked = answer, locked
        return visible

    def write(self, packet=None, *, outcome="", author_context="", peer_answer="",
              existing_scene=None, existing_projection=None, fact_review=False,
              writer_effort="auto", literary_focus=None):
        """Author once. Independent review is addressed, not a routine latency tax."""
        require(type(fact_review) is bool, "Invalid factual review selection")
        require(writer_effort in ("auto", "deep"), "Invalid writer effort")
        from . import authorial
        require(literary_focus is None or literary_focus in authorial.LITERARY_FOCI, "Invalid literary focus")
        writer_start = monotonic()
        turn = self._base_turn(self.outcome)
        if packet is None:
            scene = self.ctx.world.get("scene") or {}
            packet = self.ctx.episode.visible({
                "setting": scene.get("situation") or turn["place"],
                "shiki": " ".join(v for k, v in self.ctx.episode.body.items() if k != "positions") or "Состояние продолжается.",
                "senses": "Используй то, что доступно Шики на месте.",
                "people": [], "boundary": "Ближайшая естественная граница сцены.", "history": [],
            }) | {"time": hot.heading(turn["at"]), "place": turn["place"], "outcome": outcome}
        cast = self.ctx.world.get("cast") or {}
        actors = turn["d"]["scene"]["present"]
        network = Network(self.ctx, self.models, self.sources, gpt_answer=peer_answer,
                          legacy_keeper=self.legacy_keeper)
        memory = network.memory
        declarations = player_gate.units(self.player)
        interruption = self.outcome.get("interruption_card")
        performed = ([{**unit, "source": entry["performed"]} for unit, entry in zip(declarations, interruption["units"])
                      if entry["performed"]] if interruption else declarations)
        # Exclude unperformed words even from lookup queries and correction routing.
        writer_player = ("\n".join("#" + row["source"] + "#" if row["type"] == "action" else row["source"]
                                  for row in performed) if interruption else self.player)
        # A mechanically admitted ordinary play already has GPT's outcome.
        # Speech and mundane actions do not in themselves require another
        # long deliberation or semantic reconstruction of the entire archive.
        # A demanding literary/history task can explicitly request deep mode.
        delegated = (player_gate.SCENE_DELEGATION.fullmatch(writer_player.strip())
                     or any(row["type"] == "action" and player_gate.delegates_speech(row["source"])
                            for row in performed))
        routine = (not self.legacy_keeper and writer_effort != "deep"
                   and "decision" not in self.outcome and not interruption and not delegated
                   and not packet.get("reaction") and not self.ctx.nxt.get("reaction_window"))
        context = memory.initial(actors, writer_player, context=author_context or packet.get("author_context", ""),
                                 cited=packet.get("history", {}), shared_lookup=not interruption,
                                 routine=routine)
        # Resolve the current destination, not just the previous scene.
        context["world_context"] = memory.world_context(turn["place"])
        if self.outcome.get("confirmed_body"):
            body = self.outcome["confirmed_body"]
            context["current_shiki"]["body"] = body
            packet["shiki"] = body
            packet.setdefault("continuity", {})["body"] = body
        people = {actor: {k: cast[actor][k] for k in ("name", "look", "state", "stance") if k in cast[actor]}
                  for actor in actors if actor in cast and actor != "shiki"}
        for actor in actors:
            new_card = (turn["d"].get("cast") or {}).get(actor)
            if actor not in people and actor != "shiki" and isinstance(new_card, dict) and new_card.get("name"):
                people[actor] = {"name": public_text(new_card["name"])}
        evidence = {key: reason for key, reason, _, _ in _evidence_slots(turn, self.locked)}
        from . import authorial, project_context
        # Shared campaign rules first; role and current scene are separate.
        # Keep the replay-only path for archived three-role tests.
        if self.legacy_keeper:
            author = (ROOT / "campaigns/shiki/GM_CORE.md").read_text(encoding="utf-8")
            skill = (authorial.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
            system = prompts.WRITE + "\n\n" + author + "\n\n" + skill
        else:
            system = project_context.instructions(self.ctx.nxt, include_author_direction=False) + "\n\n=== Текущая задача: писатель ===\n" + prompts.WRITE
        interlocutors = [actor for actor in actors if actor not in ("shiki", "player")]
        focus = literary_focus or ("embodied" if packet.get("treatment") else
                                   "ensemble" if len(interlocutors) > 1 else
                                   "dialogue" if interlocutors else "ordinary")
        classic, example = authorial.reference_material(self.ctx.nxt,
            combat=bool(packet.get("reaction") or self.ctx.nxt.get("reaction_window")),
            focus=focus)
        context["literary_examples"] = {"classic": classic, "game": example}
        ages = self.ctx.nxt.get("ages")
        if isinstance(ages, dict) and ages:
            context["established_ages"] = ages
        # A scoped authorship boundary, never a quotation of the request in
        # system text. Explicit delegation remains with the player.
        if (not player_gate.SCENE_DELEGATION.fullmatch(writer_player.strip())
                and not any(row["type"] == "action" and player_gate.delegates_speech(row["source"])
                            for row in performed)):
            spoken = [row["source"] for row in performed if row["type"] == "speech"]
            packet["dialogue"] = {"Шики": {"произносит вслух": spoken} if spoken else "нет заявленной реплики",
                                  "собственные реплики": [who for who in actors if who not in ("shiki", "player")]}
            system += "\n" + (prompts.SPOKEN if spoken else prompts.SILENT)
        ordinary = "decision" not in self.outcome
        fields = [key for key in PROJECTION_FIELDS
                  if not ordinary or key not in {"entity_facts", "canon+", "cognition"}]
        positions = turn["d"]["scene"].get("positions")
        if positions:
            packet["positions"] = public_text(positions)
            packet.get("continuity", {}).pop("positions", None)
        if turn["place"] != self.ctx.world["cursor"].get("place"):
            packet.get("continuity", {}).pop("positions", None)
            # Unrelated prose (including dialogue and old positions) otherwise
            # competes with the current action. Keep IDs and exact on-demand
            # access. Preserve continuity if any participant or citation overlaps.
            previous = set((self.ctx.world.get("scene") or {}).get("present", [])) - {"shiki"}
            if not previous.intersection(actors) and "decision" in self.outcome:
                cited = {ident for ref in self.outcome["visible"].get("history", [])
                         if isinstance(ref, str) for ident in ID.findall(ref)}
                cited.update(i for p in packet.get("people", []) for i in p.get("sources", []))
                packet["episode"] = {i: gm for i, gm in packet.get("episode", {}).items() if i in cited}
                context["prior_episode_ids"] = [row["turn"] for row in context.pop("recent_episode_index", [])]
                for person in context.get("family", {}).values():
                    person.pop("state", None)
            if "decision" not in self.outcome:
                packet["setting"] = turn["place"]
        if not self.legacy_keeper:
            # Keep the complete immediate predecessor at the point of writing,
            # separately labelled as continuity rather than a style reference.
            # Wire deduplication reuses the same literal in episode/history.
            previous_id = self.ctx.nxt["cursor"]
            previous = (packet.get("episode") or {}).get(previous_id)
            if not previous:
                previous = (self.sources.get(previous_id) or {}).get("gm")
            if previous:
                packet["preceding_scene"] = {
                    "turn": previous_id, "text": previous,
                    "relation": ("same_scene" if turn["place"] == self.ctx.world["cursor"].get("place")
                                 else "transition"),
                }
        heading = packet["time"]
        packet["heading"] = f'**{heading["date"]} · {heading["time"]}**'
        writer_units = ([{**unit, "source": entry["performed"], "outcome": entry["outcome"]}
                         for unit, entry in zip(declarations, interruption["units"])]
                        if interruption else declarations)
        writer_input = {
            "player": writer_player, "scene_context": packet, "present": actors, "people": people,
            "literary_memory": context, "arbiter_context": author_context or packet.get("author_context", ""),
            "peer_answer": peer_answer,
            "confirmed_inventory_changes": {k: v for k, v in turn["d"].get("things", {}).items() if inventory.tracked(k)},
            "turn_id": turn["id"], "units": writer_units,
            "interruption_card": interruption,
            "evidence": evidence, "editable_fields": fields, "ordinary_scene": ordinary,
        }
        if not self.legacy_keeper:
            writer_input["shared_game_context"] = project_context.snapshot(self.ctx)
            writer_input["routine_continuation"] = routine
            from . import author_context
            context["author_perspective"] = author_context.for_scene(
                ROOT, cursor=self.ctx.nxt["cursor"], scene=packet,
                player=" ".join(row["source"] for row in performed), people=people)
            if echo := memory.echo():
                writer_input["echo"] = echo
        self._time("writer_context", writer_start)
        if existing_scene is None:
            draft = self.models.call("writer", "write", system, writer_input, memory_lookup=memory.lookup,
                                     peer_lookup=lambda question: network.ask("writer", question))
            gm, projection = _text(draft["scene"], "scene"), draft.get("projection") or {}
        else:
            gm, projection = _text(existing_scene, "scene"), existing_projection
        # Live game: GPT keeps memory and arbitrates; DeepSeek writes.
        # Neither an old flag nor a prepared battle can call a remote reviewer.
        if self.legacy_keeper and (fact_review or "decision" in self.outcome or existing_scene is not None):
            writer_input["fact_review"] = True
            return self.review_and_finish(gm, projection, writer_input)
        self.draft = gm
        return self._finish_projection(gm, projection)

    def review_and_finish(self, gm, projection, writer_input):
        if not self.legacy_keeper:
            if projection is not None:
                return self._finish_projection(gm, projection)
            return self.finish(gm)
        from . import scene_review
        from .writer_memory import WriterMemory
        self.draft = gm
        # The sealed checkpoint stores None only AFTER successful factual review
        # when extraction of the corrected prose failed. Do not review it again.
        if projection is None:
            return self._finish_reviewed(gm, writer_input, resume=True)
        start = monotonic()
        try:
            catalog = scene_review.sources(self, writer_input, WriterMemory(self.ctx, self.sources), gm)
            spans = scene_review.historical_spans(gm)
            reviewed, refresh, verdict = scene_review.checked_review(
                self.models, prompts.SCENE_REVIEW, {
                    "scene": gm, "projection": projection, "source_catalog": catalog,
                    "historical_spans": spans,
                    "turn_id": self.ctx.nxt["next_id"],
                }, report=self.emit)
        except (ProviderUnavailable, ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            raise ReviewDraft(gm, projection, writer_input) from error
        self.draft = gm = reviewed
        self._time("scene_review_applied", start, edits=len(verdict["edits"]), refresh=refresh)
        if refresh:
            return self._finish_reviewed(gm, writer_input)
        return self._finish_projection(gm, projection)

    def _finish_projection(self, gm, projection):
        """Normal mechanical/state admission with source-bound writer memory."""
        actors = self._base_turn(self.outcome)["d"]["scene"]["present"]
        try:
            return self.finish(gm, projection=self._clean_writer_projection(projection, actors))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
            self._time("memory_projection_deferred", monotonic(), reason=type(error).__name__)
            # Do not generate a second scene or reconsult an LLM. If the
            # auxiliary delta is faulty, save the original prose with the
            # confirmed arbiter transition and a recoverable memory marker.
            try:
                minimal = self._clean_writer_projection(projection, actors, minimal=True)
                accepted = self.finish(gm, projection=minimal)
                accepted["review"]["memory_pending"] = True
                return accepted
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as failure:
                raise DraftAvailable(gm, "state_transition") from failure


    def _finish_reviewed(self, gm, writer_input, *, resume=False):
        """Project fact-checked prose without regenerating or reviewing it again.

        Only an ordinary scene with no player units or required evidence can
        use the existing journal-first memory_pending path without extraction.
        All normal state admission, chapter checks and CAS still apply.
        """
        base = self._base_turn(self.outcome)
        can_defer = ("decision" not in self.outcome
                     and not player_gate.units(self.player)
                     and not self.outcome.get("interruption_card")
                     and not any(_evidence_slots(base, self.locked)))
        if not resume or not can_defer:
            try:
                return self.finish(gm, review_context=writer_input)
            except (ProviderUnavailable, ValueError, KeyError, TypeError,
                    AttributeError, OverflowError) as error:
                self._time("reviewed_extraction_failed", monotonic(),
                           reason=type(error).__name__)
                if not can_defer:
                    raise ReviewDraft(gm, None, writer_input) from error
        try:
            minimal = self._clean_writer_projection({}, base["d"]["scene"]["present"], minimal=True)
            accepted = self.finish(gm, projection=minimal)
            accepted["review"]["memory_pending"] = True
            self._time("reviewed_memory_deferred", monotonic())
            return accepted
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
            raise ReviewDraft(gm, None, writer_input) from error

    def _clean_writer_projection(self, value, actors, *, minimal=False):
        """Keep valid new memory; repair bookkeeping without judging fiction."""
        value = value if isinstance(value, dict) else {}
        def short(key, fallback, limit):
            item = value.get(key)
            return item.strip()[:limit] if isinstance(item, str) and item.strip() else fallback
        result = {
            "line": short("line", "Продолжение сцены; см. дословный журнал.", hot.LINE_LIMIT),
            "situation": short("situation", "Продолжение текущего разговора; см. последний ход.", 1800),
        }
        states = value.get("states")
        if isinstance(states, dict):
            result["states"] = {actor: state.strip()[:1800] for actor, state in states.items()
                                if actor in actors and isinstance(state, str) and state.strip()}
        units = value.get("units")
        if isinstance(units, list) and len(units) == len(player_gate.units(self.player)) and all(
                isinstance(row, str) and row in agency.DISPOSITIONS for row in units):
            result["units"] = units
        evidence = value.get("evidence")
        if isinstance(evidence, dict):
            result["evidence"] = {k: v for k, v in evidence.items()
                                  if isinstance(k, str) and isinstance(v, str) and v}
        facts = value.get("facts")
        if isinstance(facts, list):
            result["facts"] = [row for row in facts if isinstance(row, dict)][:48]
        positions = value.get("positions")
        if isinstance(positions, str) and positions.strip():
            result["positions"] = positions
        if minimal:
            # Drop the faulty update, retain separately source-verified
            # semantic rows and all confirmed mechanical changes.
            result.pop("positions", None)
            return result
        delta = value.get("delta")
        if isinstance(delta, dict):
            allowed = set(PROJECTION_FIELDS)
            if "decision" not in self.outcome:
                allowed -= {"entity_facts", "canon+", "cognition"}
            patch = {key: copy.deepcopy(item) for key, item in delta.items() if key in allowed}
            # A provider may encode the same {actor,state} pairs twice,
            # including as an array in cast. Convert only unambiguous rows
            # for known participants. Other changes still need normal review.
            cast = patch.get("cast")
            if isinstance(cast, list) and all(
                    isinstance(row, dict) and set(row) == {"actor", "state"}
                    and isinstance(row["actor"], str) and row["actor"] in actors
                    and isinstance(row["state"], str) and row["state"].strip()
                    and result.get("states", {}).get(row["actor"], row["state"]) == row["state"]
                    for row in cast) and len({row["actor"] for row in cast}) == len(cast):
                patch["cast"] = {row["actor"]: {"state": row["state"]} for row in cast}
            if "scene" in patch and not isinstance(patch["scene"], dict):
                patch.pop("scene")
            # No code-level ban on new mundane participants. Actor IDs and
            # structural state are checked by the journal; the writer and GPT
            # decide whether their presence is consistent with the story.
            result["delta"] = patch
        if isinstance(value.get("present"), list):
            result["present"] = value["present"]
        return result

    def _base_turn(self, outcome):
        nxt = self.ctx.nxt
        turn = {"schema": hot.TURN_SCHEMA, "kind": "play", "id": nxt["next_id"], "at": outcome["at"],
                "place": outcome["place"], "player": self.player, "d": copy.deepcopy(outcome["d"]),
                "review": {"predecessor": nxt["cursor"], "agent_protocol": agency.PROTOCOL}}
        if self.new_chat:
            turn["chat"] = "new"
        return turn

    def _preview_reaction(self, turn):
        # Cancellation text is verified against the real scene during admission.
        preview = copy.deepcopy(turn)
        cancelled = (((((preview["d"].get("fight") or {}).get("reaction") or {})
                       .get("resolve") or {}).get("cancelled")) or [])
        preview["gm"] = " ".join(row.setdefault("evidence", row["reason"]) for row in cancelled)
        reactions.transition(self.ctx.nxt.get("reaction_window"), preview)

    def finish(self, gm, projection=None, *, review_context=None):
        """Validate the author's scene and project its played changes."""
        require(self.outcome is not None, "No confirmed proposal")
        gm = _text(gm, "scene")
        turn = self._base_turn(self.outcome)
        turn["gm"] = gm
        if projection is not None:
            # Full prose and normal fold remain primary.
            extracted = self._author_projection(turn, projection)
            return self._finalize(turn, self._normalize_extraction(turn, extracted))
        if not self.legacy_keeper:
            # No invented execution receipt. A previously saved prose draft
            # with no projection needs a GPT-supplied projection unless no
            # declaration or evidence requires one.
            require(not player_gate.units(self.player) and not any(_evidence_slots(turn, self.locked)),
                    "GPT must supply the missing source-bound projection")
            minimal = self._clean_writer_projection({}, turn["d"]["scene"]["present"], minimal=True)
            accepted = self.finish(gm, projection=minimal)
            accepted["review"]["memory_pending"] = True
            return accepted
        dst = {key: reason for key, reason, _, _ in _evidence_slots(turn, self.locked)}
        confirmed = {key: value for key, value in self.outcome["d"].items() if key in MECHANICAL_FIELDS}
        payload = {"player": self.player, "scene": gm, "turn_id": turn["id"],
                   "pre_scene_turn": self.ctx.nxt["cursor"],
                   "sources": self.sources if review_context is not None else self.data["sources"],
                   "recent_memory": self.memory,
                   **({"scene_context": review_context["scene_context"],
                       "confirmed_inventory_changes": review_context.get("confirmed_inventory_changes")}
                      if review_context is not None else {}),
                   "actors": turn["d"]["scene"]["present"],
                   "units": player_gate.units(self.player),
                   "mechanics": {"at": turn["at"], "place": turn["place"], "delta": confirmed},
                   "available_evidence": dst, "editable_fields": PROJECTION_FIELDS}
        extracted = self.models.call("keeper", "extract", prompts.EXTRACT, payload)
        try:
            return self._finalize(turn, self._normalize_extraction(turn, extracted))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            # One correction of bookkeeping, never a request to judge or rewrite the prose.
            extracted = self.models.call("keeper", "repair_memory", prompts.EXTRACT, {
                **payload, "error": str(error)[:350], "prior_answer": extracted})
            return self._finalize(turn, self._normalize_extraction(turn, extracted))

    def _author_projection(self, turn, value):
        require(isinstance(value, dict) and set(value) <= {
            "line", "situation", "positions", "present", "states", "facts",
            "units", "evidence", "delta"}, "Invalid author projection")
        patch = copy.deepcopy(value.get("delta") or {})
        require(isinstance(patch, dict) and set(patch) <= set(PROJECTION_FIELDS),
                "Author projection cannot change mechanical outcomes")
        scene = patch.setdefault("scene", {})
        require(isinstance(scene, dict), "Invalid scene projection")
        for key in ("positions", "present"):
            if key in value:
                scene[key] = value[key]
        if "present" in scene:
            require(isinstance(scene["present"], list) and all(
                isinstance(actor, str) and ACTOR.fullmatch(actor) for actor in scene["present"]),
                "Invalid scene roster")
        if "decision" not in self.outcome:
            # The arbiter, not a roster whitelist, determines fictional
            # plausibility. Ordinary prose may introduce a mundane NPC.
            require(not (set(patch) & {"entity_facts", "canon+", "cognition"}),
                    "Mechanical/consequential ledger updates require arbitration")
        from .agent_api import dumps
        units = value.get("units")
        if units is None:
            # Default only for a fully performed ordinary request. The author
            # explicitly supplies dispositions for interrupted or delegated acts.
            units = ["spoken" if unit["type"] == "speech" else "done"
                     for unit in player_gate.units(self.player)]
        evidence = value.get("evidence") or {}
        require(isinstance(evidence, dict), "Invalid author evidence")
        return {"line": value["line"], "situation": value["situation"],
                "states": value.get("states") or {}, "facts": value.get("facts") or [],
                "units": units, "evidence": [{"id": k, "quote": v} for k, v in evidence.items()],
                "patch": [{"field": k, "value_json": dumps(v)} for k, v in patch.items()]}

    def _normalize_extraction(self, turn, extracted):
        require(isinstance(extracted, dict) and set(extracted) == {
            "line", "situation", "states", "facts", "units", "evidence", "patch"}, "Invalid technical extraction")
        allowed = set(turn["d"]["scene"]["present"])
        states = extracted["states"]
        require(isinstance(states, dict) and set(states) <= allowed,
                "Unknown actor in memory extraction")
        _text(extracted["line"], "chronicle", hot.LINE_LIMIT)
        _text(extracted["situation"], "situation", 1800)
        for state in states.values():
            if state is not None:
                _text(state, "NPC state", 1800)
        facts = []
        require(isinstance(extracted["facts"], list), "Invalid extracted facts")
        for row in extracted["facts"]:
            require(isinstance(row, dict), "Invalid extracted fact")
            # A primary source from an earlier scene alone is recall. Preserve
            # it in the original archive instead of recording a new change here.
            if turn["id"] not in (row.get("sources") or []):
                continue
            if row.get("kind") == "belief" and row.get("holder") is None:
                # Preserve the uncertainty without attaching it to a guessed character.
                row = {**row, "status": "uncertain"}
            if row.get("kind") == "contradiction" and len(set(row["sources"])) < 2:
                continue
            facts.append(row)
        # Drop unsupported semantic rows, not the author's scene. The verbatim archive
        # remains authoritative and a later recall can recover a missed interpretation.
        verified = []
        hashes = _scene_hashes(self.ctx, self.sources)
        for row in facts:
            try:
                verified.extend(agent_memory.pack(turn, [row], hashes)["facts"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        # Evidence is an auxiliary projection. Duplicate and unsolicited
        # entries cannot invalidate an otherwise complete scene. Only a
        # genuinely required slot is checked during finalization.
        evidence = {}
        for row in extracted["evidence"]:
            if (isinstance(row, dict) and isinstance(row.get("id"), str)
                    and isinstance(row.get("quote"), str) and row["quote"].strip()
                    and row["quote"] in turn["gm"]):
                evidence.setdefault(row["id"], row["quote"])
        return {**extracted, "facts": verified, "hashes": hashes, "evidence": evidence,
                "delta": _delta(extracted["patch"])}

    def _extract(self, turn, extracted):
        turn["agent_memory"] = agent_memory.pack(turn, extracted["facts"], extracted["hashes"])
        turn["line"] = extracted["line"]
        turn["d"]["scene"].setdefault("situation", extracted["situation"])
        allowed = set(turn["d"]["scene"]["present"])
        for actor, state in extracted["states"].items():
            if state is None or actor not in allowed:
                continue
            cards = turn["d"].setdefault("cast", {})
            if actor not in cards:
                cards[actor] = {}
            if isinstance(cards[actor], dict):
                cards[actor].setdefault("state", state)

    def _played_delta(self, proposed):
        """Keep simulated world changes; derive present people's conduct from the actual prose."""
        recorded = copy.deepcopy(proposed)
        recorded["scene"].pop("situation", None)
        present = set(recorded["scene"]["present"]) | set(
            (self.ctx.world.get("scene") or {}).get("present") or [])
        cast = recorded.get("cast") or {}
        recorded["cast"] = {actor: patch for actor, patch in cast.items() if actor not in present}
        if "knowledge_events" in recorded:
            recorded["knowledge_events"] = [
                event for event in recorded["knowledge_events"] if event.get("actor") not in present]
        for field in ("shiki", "entity_facts", "cognition", "canon+", "obligations"):
            recorded.pop(field, None)
        return recorded

    def _finalize(self, base, extracted):
        start = monotonic()
        turn = copy.deepcopy(base)
        gm = turn["gm"]
        # The dispositions are transcription of the already written player action,
        # not a second model's judgement of the author. Retain the old receipt shape.
        units = extracted["units"] if player_gate.units(self.player) else []
        interruption = self.outcome.get("interruption_card")
        if interruption:
            units = [row["outcome"] for row in interruption["units"]]
            turn["review"]["interruption"] = copy.deepcopy(interruption)
        turn["review"]["agency"] = {"units": units, "player_sha": sha_text(self.player),
                                    "scene_sha": sha_text(gm)}
        turn["d"] = self._played_delta(turn["d"])
        _patch(turn["d"], extracted["delta"])
        self._extract(turn, extracted)
        # Never let an optional author projection erase an arbiter-confirmed item transition.
        fixed_items = {k: copy.deepcopy(v) for k, v in self.outcome["d"].get("things", {}).items()
                       if inventory.tracked(k)}
        if fixed_items:
            turn["d"].setdefault("things", {}).update(fixed_items)
        if self.outcome.get("confirmed_body"):
            turn["d"].setdefault("shiki", {})["body"] = self.outcome["confirmed_body"]
        for key, _, row, field in _evidence_slots(turn, self.locked):
            evidence = extracted["evidence"].get(key)
            require(isinstance(evidence, str) and evidence.strip() and evidence in gm,
                    "No actual scene evidence for " + key)
            if row is not None:
                row[field] = evidence
        if self.locked["receipt"]:
            turn["narrative"] = {**self.locked["receipt"], "prose": sha_text(gm)}
        # Ordinary turns have already checked the clock, chapter and open
        # reaction window before writing. Run the actual state transition
        # once, rather than replaying the full preflight on an everyday scene.
        # Complex adjudications retain the dice/resource/clinical preflight.
        if "decision" in self.outcome or any(key in turn["d"] for key in MECHANICAL_FIELDS):
            report = preflight.inspect({**self.ctx.nxt, "lag_status": None}, turn)
            require(report["mechanical_ok"], "; ".join(report["errors"]))
        self._check_transition(turn)
        self._time("validation", start)
        return turn

    def _check_transition(self, turn):
        policy_file = self.ctx.state / live_scene.POLICY_PATH
        from .isolated import _read
        policy = _read(policy_file) if policy_file.is_file() else {"enabled": True}
        known = dict(self.sources)
        for event in turn["d"].get("knowledge_events") or []:
            ident = event["source"]
            if ident != turn["id"] and ID.fullmatch(ident):
                record = self.ctx.episode.record(ident)
                if record:
                    known.setdefault(ident, record)
        errors = live_scene.validate_admission(self.ctx.world, turn, policy=policy,
                                               accepted=[{"id": ident, "kind": record.get("kind")}
                                                         for ident, record in known.items()])
        # Knowledge provenance belongs to the memory layer. Do not let a
        # semantic registration issue veto an already authored ordinary scene.
        # The lightweight retry removes unsupported auxiliary changes instead.
        require(not errors, "; ".join(errors))
        if (turn["d"].get("entity_facts") or turn["d"].get("things") or turn["d"].get("body_status")):
            from .entity_memory import load
            errors = memory_guard.transition_errors(load(self.ctx.state), turn)
            require(not errors, "; ".join(errors))
        candidate = copy.deepcopy(self.ctx.world)
        hot._recall_cast(self.ctx.state, candidate, turn)
        applied = {**turn, "_always": policy.get("always_present") or []}
        require(hot.apply_turn(candidate, applied, narrative_entry=narrative.load(self.ctx.state)),
                "World did not accept the transition")
        if expected := self.outcome.get("background"):
            scheduler.check_background(candidate, turn["id"], expected)
        errors = [row["text"] for row in candidate.get("_checks", []) if
                  row.get("turn") == turn["id"] and row.get("kind") in TECHNICAL_CHECKS]
        require(not errors, "; ".join(errors))

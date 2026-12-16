"""One split-phase turn: recall, arbitration, GPT, then sourced extraction and review."""
from __future__ import annotations

import copy
from time import monotonic

from . import (agency, agent_memory, agent_prompts as prompts, chapter_bridge, fight,
               hot, live_scene, memory_guard, narrative, player_gate, preflight, reactions)
from .agent_api import REVIEW_FIELDS, require, sha_text
from .episode import ACTOR, ID, public_text

TECHNICAL_CHECKS = {"contradiction", "things", "dice", "chakra", "body", "reaction"}
REVIEW_SCOPES = {"player_will", "mechanics", "canon", "knowledge", "reaction"}
MECHANICAL_FIELDS = {"fight", "rolls", "chakra", "heal", "body_status", "pact_events", "clocks",
                     "world_reviewed", "truth", "must_done", "news_delivered"}
LOOKUP_FIELDS = {"turns", "cards", "truth", "state", "query"}


class AuthorRevision(ValueError):
    """The actual scene conflicts with an agreed mechanical fact or the player's agency."""


def _text(value, label, maximum=None):
    require(isinstance(value, str) and value.strip()
            and (maximum is None or len(value) <= maximum), "Invalid " + label)
    return value


def _memory_sources(ctx, extra=()):
    ids = list(dict.fromkeys([*ctx.episode.recent, *ctx.primary, *extra]))
    full = {}
    for ident in ids:
        row = ctx.episode.record(ident) or {}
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
    require(isinstance(patch, dict), "Invalid technical review delta")
    # The review may restate fixed outcomes, but this projection cannot write them.
    for key in REVIEW_FIELDS:
        if key not in patch:
            continue
        value = patch[key]
        if key == "cast" and isinstance(value, dict):
            # The review writes new knowledge through source-bound events.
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
    def __init__(self, context, models, player, *, new_chat=False, emit=None):
        self.ctx, self.models = context, models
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
        projected = agent_memory.candidates(self.ctx.state, set(data["cards"]) | {
            actor.removeprefix("npc/") for actor in data["cards"]}, set(self.sources), self.ctx.local,
            cursor=self.ctx.nxt["cursor"])
        # If a stored interpretation is relevant, retrieve its original documents before using it.
        refs = {ident for row in projected for ident in row["sources"]}
        self.sources.update(_memory_sources(self.ctx, refs - self.sources.keys()))
        hashes = _scene_hashes(self.ctx, self.sources)
        projected = [row for row in projected if all(
            hashes.get(ref) == row["hashes"].get(ref) for ref in row["sources"])]
        self._time("retrieval", start, sources=len(self.sources),
                   semantic=any("смысл" in row.get("how", "") for row in data["recall"].get("hits", [])))
        memory_current = {k: v for k, v in data["next"].items() if k in
                          ("cursor", "place", "lag", "ages", "canon", "scene_facts", "due")}
        request = {"player": self.player, "current": memory_current, "cards": data["cards"],
                   "sources": self.sources, "memory_candidates": projected, "retrieval": data["recall"]}
        answer = self.models.call("keeper", "recall", prompts.RECALL, request)
        require(isinstance(answer.get("facts"), list), "Keeper did not return sourced facts")
        self.memory = []
        unresolved = []
        for row in answer["facts"]:
            try:
                if row["kind"] == "contradiction":
                    require(len(set(row["sources"])) >= 2, "A contradiction needs both source IDs")
                self.memory.extend(agent_memory.validate_rows([row], self.sources))
            except (ValueError, KeyError, TypeError) as error:
                # The unconfirmed reading can help the arbiter locate evidence,
                # but it cannot be written back as established canon or as a known belief.
                unresolved.append({"reading": row, "problem": str(error)})
        # Exact primary texts remain available to both technical agents. The arbiter also
        # gets hidden state, but only the writer's projection leaves this process.
        selected = list(dict.fromkeys(i for row in self.memory for i in row["sources"]))
        recent = list(self.ctx.episode.recent)[-2:]
        # Keep whole records, prioritizing the current exchange and changes selected
        # by the keeper. The arbiter can dereference all additional source IDs.
        selected = recent + [i for i in selected if i not in recent][:4]
        self.data = {**data, "memory": self.memory, "uncertain_readings": unresolved,
                     "sources": {i: self.sources[i] for i in selected if i in self.sources}}
        self.data.pop("episode", None)
        self.data.pop("primary", None)

    def prepare(self):
        require(self.outcome is None, "Turn already prepared")
        self._recall()
        return self._arbitrate()

    def revise(self, correction):
        require(self.outcome is not None and not self.revised, "An author revision is already used")
        self.revised = True
        return self._arbitrate(_text(correction, "author correction", 6000))

    def _arbitrate(self, correction=None):
        nxt = self.ctx.nxt
        data = self.data
        complex_turn = bool({"combat", "medical", "medicine"} & set(data.get("routes", [])) or
                            nxt.get("reaction_window") or nxt.get("must"))
        if correction:
            data = {**data, "author_correction": correction, "previous_proposal": {
                key: self.outcome[key] for key in ("at", "place", "d", "decision")}}
        from .agent_api import dumps
        system = prompts.ARBITRATE + "\nПравила мира:\n" + dumps(data["rules"])
        request = {key: value for key, value in data.items() if key != "rules"}
        answer = self.models.call("arbiter", "revise" if correction else "arbitrate",
                                  system, request, deliberate=complex_turn)
        if "lookup" in answer and "d" not in answer:
            query = answer["lookup"]
            require(isinstance(query, dict) and set(query) <= LOOKUP_FIELDS, "Invalid source request")
            for key in ("turns", "cards", "truth", "state"):
                if key in query:
                    require(isinstance(query[key], list) and len(query[key]) <= 8
                            and all(isinstance(item, str) for item in query[key]), "Invalid source list")
            more = self.ctx.lookup(query)
            self.sources.update(_memory_sources(self.ctx))
            answer = self.models.call("arbiter", "resolve_sources", system +
                                      "\nЗапрос источника уже выполнен. Верни решение или blocked.",
                                      {**request, "additional": more, "sources": self.sources}, deliberate=complex_turn)
        mandatory = {"at", "place", "d", "visible"}
        if answer.get("blocked") is True:
            raise ValueError("Arbitration found no grounded outcome: " + str(answer.get("reason", ""))[:180])
        require(mandatory <= answer.keys(), "Arbitration omitted fields: " + ",".join(sorted(mandatory - answer.keys())))
        answer = {key: value for key, value in answer.items() if key in mandatory | {"suggestion", "decision", "interventions", "disclosures"}}
        answer.setdefault("suggestion", "")
        require(hot.parse_at(answer["at"]) >= hot.parse_at(nxt["lag"]["at"]), "Backdated proposal")
        d = answer["d"]
        require(isinstance(d, dict) and isinstance(d.get("scene"), dict)
                and isinstance(d["scene"].get("present"), list), "Missing scene roster")
        require(all(isinstance(actor, str) and ACTOR.fullmatch(actor) for actor in
                    [*d["scene"]["present"], *(d.get("cast") or {})]), "Invalid actor ID")
        raw_visible = answer["visible"]
        require(isinstance(raw_visible, dict), "Missing perceivable context")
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
            "setting": setting, "shiki": " ".join(state_body.values()) or "Состояние продолжается.",
            "senses": "Обстановка доступна восприятию Шики.", "people": [], "history": [],
            "boundary": "Ближайшая естественная граница сцены.",
        } | {key: value for key, value in raw_visible.items() if value}
        require(all(isinstance(decision[key], list) for key in ("acts", "interventions", "disclosures")),
                "Invalid decisions")
        _pool(d, nxt, self.ctx.world)
        turn = self._base_turn(answer)
        locked = chapter_bridge.lock(self.ctx.plan, nxt, turn, decision)
        # Verify a proposed reaction before giving the writer an attack outcome.
        self._preview_reaction(turn)
        visible = self.ctx.episode.visible(answer["visible"])
        suggestion = answer["suggestion"]
        visible.update({"place": public_text(answer["place"]), "time": hot.heading(answer["at"]),
                        "outcome": public_text(decision["result"]), "change": public_text(decision["change"]),
                        "acts": [public_text(value) for value in decision["acts"]],
                        "suggestion": {"actor": suggestion["actor"],
                                       "initiative": public_text(suggestion["initiative"])}
                        if isinstance(suggestion, dict) and suggestion.get("actor") not in (None, "", "shiki", "player")
                        and suggestion.get("initiative") else None,
                        "observations": locked["observations"]})
        opening = (((d.get("fight") or {}).get("reaction") or {}).get("open"))
        if opening:
            visible["reaction"] = {key: public_text(opening[key]) for key in ("perception", "position", "window")}
            visible["reaction"]["threats"] = [public_text(row["threat"]) for row in opening["attacks"]]
        self.outcome, self.locked = answer, locked
        return visible

    def _base_turn(self, outcome):
        nxt = self.ctx.nxt
        turn = {"schema": hot.TURN_SCHEMA, "id": nxt["next_id"], "at": outcome["at"],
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

    def finish(self, gm):
        require(self.outcome is not None, "No confirmed proposal")
        gm = _text(gm, "scene")
        turn = self._base_turn(self.outcome)
        turn["gm"] = gm
        dst = {key: reason for key, reason, _, _ in _evidence_slots(turn, self.locked)}
        payload = {"player": self.player, "scene": gm, "turn_id": turn["id"],
                   "pre_scene_turn": self.ctx.nxt["cursor"],
                   "sources": self.data["sources"], "recent_memory": self.memory,
                   "actors": turn["d"]["scene"]["present"]}
        extracted = self.models.call("keeper", "extract", prompts.EXTRACT, payload)
        try:
            extracted = self._normalize_extraction(turn, extracted)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            extracted = self.models.call("keeper", "repair_memory", prompts.EXTRACT, {
                **payload, "error": str(error)[:350], "prior_answer": extracted})
            extracted = self._normalize_extraction(turn, extracted)
        confirmed = {key: value for key, value in self.outcome["d"].items() if key in MECHANICAL_FIELDS}
        review_data = {"memory_candidates": [{"index": index, **row}
                       for index, row in enumerate(extracted["facts"])],
                       **payload, "units": player_gate.units(self.player),
                       "mechanics": {"at": turn["at"], "place": turn["place"], "delta": confirmed,
                                     "chapter": self.locked["receipt"]},
                       "rules": self.data["rules"], "world": self.data["world"],
                       "editable_fields": REVIEW_FIELDS,
                       "established": {key: self.data["next"][key] for key in
                                       ("canon", "fences", "scene_facts") if key in self.data["next"]},
                       "available_evidence": dst}
        review = self.models.call("arbiter", "submit_review", prompts.REVIEW, review_data)
        try:
            return self._finalize(turn, extracted, review)
        except AuthorRevision:
            raise
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            # One repair round addresses technical metadata only. The accepted bytes of the
            # author's draft and locked arbitration are supplied again and cannot be changed.
            review = self.models.call("arbiter", "repair_review", prompts.REVIEW, {
                **review_data, "error": str(error)[:350], "prior_answer": review})
            return self._finalize(turn, extracted, review)

    def _normalize_extraction(self, turn, extracted):
        require(isinstance(extracted, dict) and set(extracted) == {
            "line", "situation", "states", "facts"}, "Invalid memory extraction")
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
        verified = agent_memory.pack(turn, facts, _scene_hashes(self.ctx, self.sources))
        return {**extracted, "facts": verified["facts"]}

    def _extract(self, turn, extracted, decisions):
        facts = agent_memory.reviewed(extracted["facts"], decisions)
        turn["agent_memory"] = agent_memory.pack(turn, facts, _scene_hashes(self.ctx, self.sources))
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

    def _finalize(self, base, extracted, review):
        start = monotonic()
        turn = copy.deepcopy(base)
        gm = turn["gm"]
        if review.get("status") == "author":
            scope = review.get("scope")
            require(scope in REVIEW_SCOPES, "Recheck: an author objection needs a factual scope")
            require(scope != "player_will" or review.get("actor") == "shiki",
                    "Recheck: NPC initiative is not a player action")
            quote = review.get("quote")
            require(isinstance(quote, str) and quote.strip() and quote in gm,
                    "Recheck: quote the concrete factual conflict in the scene")
            raise AuthorRevision(_text(review["issue"], "issue", 800))
        require(review.get("status") in ("accept", "accepted"), "Invalid technical review")
        review = {"evidence": {}, "delta": {}, "units": [], "memory": [], **review}
        units = review["units"] if player_gate.units(self.player) else []
        turn["review"]["agency"] = {"units": units, "player_sha": sha_text(self.player),
                                    "scene_sha": sha_text(gm)}
        turn["d"] = self._played_delta(turn["d"])
        _patch(turn["d"], review["delta"])
        self._extract(turn, extracted, review["memory"])
        for key, _, row, field in _evidence_slots(turn, self.locked):
            evidence = review["evidence"].get(key)
            require(isinstance(evidence, str) and evidence.strip() and evidence in gm,
                    "No actual scene evidence for " + key)
            if row is not None:
                row[field] = evidence
        if self.locked["receipt"]:
            turn["narrative"] = {**self.locked["receipt"], "prose": sha_text(gm)}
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
        require(not errors, "; ".join(errors))
        if (turn["d"].get("entity_facts") or turn["d"].get("things") or turn["d"].get("body_status")):
            from .entity_memory import load
            errors = memory_guard.transition_errors(load(self.ctx.state), turn)
            require(not errors, "; ".join(errors))
        candidate = copy.deepcopy(self.ctx.world)
        hot._recall_cast(self.ctx.state, candidate, turn)
        require(hot.apply_turn(candidate, turn, narrative_entry=narrative.load(self.ctx.state)),
                "World did not accept the transition")
        errors = [row["text"] for row in candidate.get("_checks", []) if
                  row.get("turn") == turn["id"] and row.get("kind") in TECHNICAL_CHECKS]
        require(not errors, "; ".join(errors))

"""Role boundaries, a real Git CAS and replay through the normal live HOT fold."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import agent_memory, fight, hot, isolated, overlay, player_gate
from rpg_engine.agent_api import ProviderUnavailable, sha_text
from rpg_engine.scene_host import Conflict, git, publish, snapshot
from rpg_engine.turn_agents import NeedsArbitration, Turn as LiveTurn


def Turn(*args, **kwargs):
    # Replay old three-role tests explicitly; new tests below use the live binding.
    return LiveTurn(*args, legacy_keeper=True, **kwargs)
from tests.test_hot import base

AT, END = "0028-09-16T15:02:00", "0028-09-16T15:02:01"
OLD, NEW = "s46.text.073", "s46.text.074"
PLAYER = "  #киваю#\n"
PREVIOUS = "**16 сентября 1305 года · 15:02**\n\nПапка лежала на коленях.\n\n**Ход Шики.**"
GM = "**16 сентября 1305 года · 15:02**\n\nШики кивнул. Экземпляр пока остался у Нори.\n\n**Ход Шики.**"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return overlay.blob_sha(raw)


def fixture(root):
    recovery = root / "recovery"
    world = base()
    world.update(session=46, cursor={"id": OLD, "seq": 73, "at": AT, "place": "Кабинет"},
                 scene={"present": ["nori"], "as_of": OLD}, shiki={"body": "Ноет плечо."},
                 last={"id": OLD, "player": "x", "gm": PREVIOUS})
    world["offscreen"]["clocks"]["courier"] = {"what": "Отправить письмо", "due": END}
    write(recovery / "HOT.json", world)
    write(recovery / "GM_ONLY.json", {"offscreen": {"truth": {"key": "Скрытый ход"}},
                                      "psyche": {"nori": {"motives": "Скрытый мотив"}}})
    write(recovery / "GM_BRIEF.json", {"cursor": {"id": OLD}})
    write(root / "memory/npc/nori.md", {"wants": "Ведёт своё дело"})
    previous_player = "дальше по игре"
    sha = write(recovery / "TURN.json", {"schema": hot.TURN_SCHEMA, "id": OLD, "gm": PREVIOUS,
                "place": "Кабинет", "at": AT, "player": previous_player,
                "review": {"agent_protocol": "npr-agents/1", "agency": {
                    "player_sha": sha_text(previous_player), "scene_sha": sha_text(PREVIOUS),
                    "units": ["context" for _ in player_gate.units(previous_player)]}}})
    nxt = {"schema": "npr-next/1", "cursor": OLD, "next_id": NEW, "turn_file": sha,
           "place": "Кабинет", "present": {"nori": {"name": "Нори"}},
           "scene_context": {"as_of": OLD, "shiki": {"body": "Ноет плечо."}},
           "lag": {"at": AT, "recorded_turn": OLD, "dice_for": NEW}, "dice": fight.dice(world)}
    write(recovery / "NEXT.json", nxt)
    return nxt


def fact(kind, text, source, *, status="current"):
    return {"kind": kind, "status": status, "text": text, "actors": ["shiki", "nori"],
            "holder": None, "sources": [source]}


class Models:
    def __init__(self):
        self.stages = []
        self.failure = None
        self.malformed = False

    def arbitration(self, *, revised=False):
        acts = ["Нори придерживает папку"] if revised else ["Нори ждёт"]
        return {"at": END, "place": "Кабинет",
                    "d": {"scene": {"present": ["nori"], "positions": "У стола"},
                          "clocks": {"courier": {"done": "Курьер независимо отправил письмо."}}},
                    "decision": {"result": "Шики кивнул", "change": "Разговор продолжается",
                                 "acts": acts, "cause": "Скрытый мотив",
                                 "interventions": [], "disclosures": []},
                    "visible": {"setting": "Папка у Нори.", "shiki": "Ноет плечо.", "senses": "Шорох бумаги.",
                                "people": [], "boundary": "Разговор открыт.", "history": []},
                    "suggestion": "Нори придерживает папку"}

    def call(self, role, stage, prompt, data, **kwargs):
        self.stages.append(stage)
        if stage == self.failure:
            raise ProviderUnavailable(role, "rate limited")
        if stage == "recall":
            return {"facts": [fact("condition", "У Нори папка.", OLD)]}
        if stage == "scene_review":
            assert role == "keeper"
            return {"edits": [], "refresh_projection": False, "unresolved": [],
                    "history_checks": [{"index": span["index"], "status": "not_historical",
                                        "source": "", "evidence": "", "reason": "Fixture"}
                                       for span in data.get("historical_spans", [])]}
        if stage == "write":
            assert role == "writer" and "Скрытый мотив" not in repr(data)
            return {"scene": GM, "projection": {"line": "Шики кивнул.",
                     "situation": "Экземпляр остался у Нори.",
                     "states": {"nori": "Папка на коленях.", "absent": "В другом месте."}}}
        if stage in ("extract", "repair_memory"):
            return {"line": "Нори удерживает экземпляр.",
                    "situation": "Шики кивнул у стола. Экземпляр остался у Нори.",
                    "states": {"nori": "Папка на коленях."},
                    "facts": [fact("action", "Экземпляр остаётся у Нори", NEW)],
                    "units": [] if self.malformed and stage == "extract" else ["done"],
                    "evidence": [], "patch": []}
        raise AssertionError("Unexpected external stage: " + stage)


class TurnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "game"
        self.root.mkdir()
        self.nxt = fixture(self.root)
        self.models = Models()

    def flow(self):
        return Turn(isolated.Context(self.root), self.models, PLAYER, new_chat=True)

    def settle(self, flow):
        flow.prepare()
        return flow.arbitrate(flow.models.arbitration())

    def test_routine_prefetch_keeps_explicit_sources_and_disables_broad_query(self):
        from unittest.mock import patch
        from rpg_engine.writer_memory import WriterMemory
        flow = LiveTurn(isolated.Context(self.root), self.models, "Дальше по игре")
        memory = WriterMemory(flow.ctx, flow.sources)
        with patch.object(memory, "lookup", return_value={"sources": {}}) as lookup:
            memory.shared(["nori"], "Дальше по игре",
                          context=f"Хронология отношений. Источник {OLD}.", routine=True)
        self.assertEqual(lookup.call_args.args[0],
                         {"query": "", "turns": [OLD], "actors": ["nori"]})

    def test_player_voice_and_interruption_are_scoped_before_lookup(self):
        from unittest.mock import patch
        from rpg_engine import agent_prompts, scheduler, writer_context
        from rpg_engine.writer_memory import WriterMemory
        source = "Нори, подай мне тетрадь. #вспоминаю историю подполья#"
        flow = Turn(isolated.Context(self.root), self.models, source)
        flow.ctx.world["offscreen"]["clocks"] = {
            "courier": {"due": END, "what": "Звонок", "interrupt": True}}
        packet = flow.prepare(until="0028-09-16T15:02:06", recall="local")
        card = packet["event_window"]["cards"][0]
        decision = self.models.arbitration()
        decision["interruption"] = {"source": card["source"], "at": END, "visible": "Звонок",
                                    "units": [{"outcome": "interrupted", "performed": "Нори, подай мне"},
                                              {"outcome": "deferred", "performed": ""}]}
        visible = flow.arbitrate(decision)
        with patch.object(WriterMemory, "lookup", side_effect=AssertionError("Deferred lookup")), \
                patch.object(self.models, "call", wraps=self.models.call) as writer:
            turn = flow.write(visible)
            data = writer_context.pack(next(call.args for call in writer.call_args_list if call.args[1] == "write")[3])
        self.assertEqual(turn["player"], source)
        self.assertEqual(turn["review"]["agency"]["units"], ["interrupted", "deferred"])
        self.assertNotIn("подполья", repr(data))
        self.assertIn(agent_prompts.SPOKEN, next(call.args for call in writer.call_args_list if call.args[1] == "write")[2])
        self.assertEqual(data["current_scene"]["declaration"]["sequence"][0]["speaker"], "Мугами Шики")
        self.assertEqual(data["current_scene"]["dialogue"]["Шики"], {"произносит вслух": ["Нори, подай мне"]})

    def test_remembered_private_context_is_not_a_spoken_line(self):
        from unittest.mock import patch
        private, speech = "вспоминаю разговор на набережной", "Я тогда отказался?"
        player = "#" + private + "# " + speech
        flow = Turn(isolated.Context(self.root), self.models, player)
        flow.prepare_dialogue(AT)
        with patch.object(self.models, "call", wraps=self.models.call) as writer:
            turn = flow.write(outcome="Шики вспоминает разговор и задаёт вопрос.")
        data = next(call.args for call in writer.call_args_list if call.args[1] == "write")[3]
        self.assertEqual(turn["player"], player)
        self.assertEqual(data["scene_context"]["dialogue"]["Шики"], {"произносит вслух": [speech]})
        self.assertEqual(data["units"][0]["source"], private)

    def test_mute_action_and_delegation_use_different_authority(self):
        from unittest.mock import patch
        from rpg_engine import agent_prompts
        for player, silent in (("#киваю#", True), ("#вспоминаю разговор#", True),
                               ("#не говорю ни слова#", True), ("#отвечаю кивком#", True),
                               ("#рассказываю Нори о поездке#", False)):
            flow = Turn(isolated.Context(self.root), self.models, player)
            flow.prepare_dialogue(AT)
            with patch.object(self.models, "call", wraps=self.models.call) as writer:
                flow.write(outcome="Шики завершил действие.")
            self.assertEqual(agent_prompts.SILENT in next(call.args for call in writer.call_args_list if call.args[1] == "write")[2], silent)
            voice = next(call.args for call in writer.call_args_list if call.args[1] == "write")[3]["scene_context"].get("dialogue")
            if silent:
                self.assertEqual(voice, {"Шики": "нет заявленной реплики", "собственные реплики": ["nori"]})
            else:
                self.assertIsNone(voice)

    def test_interrupting_attack_preserves_both_the_cue_and_the_open_window(self):
        from rpg_engine.writer_context import pack
        data = {"literary_memory": {}, "scene_context": {"reaction": {"status": "Удар в пути."}},
                "interruption_card": {"visible": "Дверь распахнулась."}}
        stop = pack(data)["current_scene"]["stop_at"]
        self.assertEqual(stop, "Дверь распахнулась. Удар в пути.")
        data["interruption_card"] = {"at": END}
        with self.assertRaisesRegex(ValueError, "visible interruption"):
            pack(data)

    def test_projected_keeper_uses_actual_roster_and_confirmed_sources(self):
        from unittest.mock import patch
        ctx = self.flow().ctx
        ctx.world["scene"]["present"] = ["tetsu"]
        ctx.world.setdefault("cast", {})["tetsu"] = {"name": "Тэцу", "since": {"state": "s42.text.017"}}
        ctx.nxt["confirmed_current_facts"] = {"tetsu": {"source": "s45.text.031"}}
        with patch.object(ctx, "recall", return_value={"hits": []}) as recall, \
                patch.object(ctx, "add_sources") as sources:
            ctx.payload("Вопрос")
        recall.assert_called_once_with("Вопрос Тэцу")
        self.assertIn("s42.text.017", sources.call_args.args[0])
        self.assertIn("s45.text.031", sources.call_args.args[0])

    def test_treatment_packet_preserves_residual_without_inventing_a_diagnosis(self):
        flow = self.flow()
        flow.ctx.world["injuries"] = {"nori": [{"where": "предплечье", "bleed": True},
                                              {"where": "скрытая травма", "lost": "приватно"}]}
        flow.prepare(recall="local")
        ans = self.models.arbitration()
        ans["d"]["heal"] = [{"who": "nori", "where": "предплечье", "stop": True,
                             "residual": {"lost": "слабость кисти"}},
                            {"who": "absent", "where": "скрытая травма", "stop": True}]
        ans["decision"]["result"] = "Кровотечение остановлено."
        visible = flow.arbitrate(ans)
        self.assertEqual(visible["treatment"], [{"patient": "nori", "site": "предплечье",
                         "before_treatment": {"bleeding": True},
                         "cause": "В начале помощи кровь ещё идёт. Кровотечение останавливает проводимое сейчас лечение.",
                         "after_treatment": {"bleeding_stopped": True, "remaining_impairment": "слабость кисти"}}])
        self.assertNotIn("скрытая травма", repr(visible))
        self.assertIn("Предел осмотра", visible["boundary"])

    def test_grace_does_not_disclose_offscreen_plans(self):
        from unittest.mock import patch
        flow = self.flow()
        world = flow.ctx.world
        world["offscreen"]["clocks"] = {}
        world["_psyche"]["courier"] = {"intent": {"dispatch": {
            "due": "0028-09-16T14:02:01", "if_unopposed": "Секретное письмо"}}}
        proposal = flow.prepare_dialogue(END)
        self.assertEqual(len(proposal["background"]), 1)
        with patch.object(self.models, "call", wraps=self.models.call) as writer:
            turn = flow.write(outcome="Шики кивнул.")
            self.assertNotIn("Секретное письмо", repr(next(call.args for call in writer.call_args_list if call.args[1] == "write")[3]))
        self.assertEqual(self.models.stages, ["write"])
        self.assertNotIn("background", turn)
        self.assertNotIn("news_delivered", turn["d"])
        self.assertTrue(hot.apply_turn(world, turn))
        self.assertEqual(world["_will"]["happened"][-1]["plan"], "dispatch")
        self.assertEqual(world["_will"]["happened"][-1]["shown"], 0)

    def test_unattended_grace_allows_movement_but_not_newly_present_actor(self):
        flow = self.flow()
        world = flow.ctx.world
        world["offscreen"]["clocks"] = {}
        world["_psyche"]["courier"] = {"intent": {"dispatch": {
            "due": "0028-09-16T14:02:01", "if_unopposed": "Секретное письмо"}}}
        with self.assertRaises(NeedsArbitration):
            flow.prepare_dialogue(END, place="Площадка",
                                  scene={"present": ["courier"], "positions": "У курьера"})
        proposal = flow.prepare_dialogue(END, place="Площадка",
                                         scene={"present": ["nori"], "positions": "На площадке"})
        self.assertEqual(len(proposal["background"]), 1)
        turn = flow.write(outcome="Шики кивнул.")
        self.assertEqual(turn["place"], "Площадка")
        self.assertEqual(self.models.stages, ["write"])
        self.assertNotIn("news_delivered", turn["d"])

    def test_local_prepare_does_not_skip_the_arbiter(self):
        flow = self.flow()
        flow.ctx.world["offscreen"]["clocks"] = {"courier": {"due": END, "what": "Письмо"}}
        prepared = flow.prepare(until=END, recall="local")
        self.assertEqual(prepared["sources"][OLD], PREVIOUS)
        self.assertEqual(self.models.stages, [])
        self.assertEqual(prepared["event_window"]["cards"][0]["kind"], "clock")
        confirmed = flow.write(flow.arbitrate(self.models.arbitration()))
        self.assertEqual(self.models.stages, ["write", "scene_review"])
        self.assertIn("courier", confirmed["d"]["clocks"])

    def test_new_roster_keeps_history_reachable_without_old_positions(self):
        from unittest.mock import patch
        from rpg_engine.writer_context import pack
        flow = self.flow()
        flow.ctx.episode.body["positions"] = "За старым столом."
        flow.prepare(recall="local")
        ruling = self.models.arbitration()
        ruling.update(place="Площадка")
        ruling["visible"]["setting"] = "На песке"
        ruling["d"]["scene"] = {"present": ["tetsu"], "positions": "В одном шаге."}
        visible = flow.arbitrate(ruling)
        with patch.object(self.models, "call", wraps=self.models.call) as writer:
            flow.write(visible)
            data = pack(next(call.args for call in writer.call_args_list if call.args[1] == "write")[3])
        self.assertEqual(data["current_scene"]["positions"], "В одном шаге.")
        self.assertNotIn("За старым столом.", repr(data["current_scene"]))
        self.assertNotIn(PREVIOUS, repr(data))
        self.assertEqual(flow.ctx.episode.scene(OLD), PREVIOUS)

    def test_keeper_needs_played_evidence_and_scoped_participants(self):
        row = fact("action", "Юи спрашивает отца", OLD)
        quote = "Юи, а у тебя когда экзамен?"
        row["evidence"] = {"source": OLD, "quote": quote, "subject": "shiki", "recipient": "nori"}
        with self.assertRaises(ValueError):
            agent_memory.grounded_recall(row, {OLD: {"gm": PREVIOUS, "player": quote}})
        with self.assertRaises(ValueError):
            agent_memory.grounded_recall({**row, "evidence": {**row["evidence"], "source": NEW}},
                                         {OLD: {"gm": quote}, NEW: {"gm": quote}})
        row["evidence"]["recipient"] = "unknown"
        with self.assertRaises(ValueError):
            agent_memory.grounded_recall(row, {OLD: {"gm": quote}})
        row["evidence"]["recipient"] = "nori"
        row["text"] = "Шики задаёт вопрос."
        self.assertEqual(agent_memory.grounded_recall(row, {OLD: {"gm": quote}})["evidence"]["quote"], quote)

    def test_live_prepared_scene_never_calls_remote_keeper(self):
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        prepared = flow.prepare()
        self.assertIn(OLD, prepared["sources"])
        self.assertEqual(models.stages, [])
        turn = flow.write(flow.arbitrate(models.arbitration()), fact_review=True)
        self.assertEqual(models.stages, ["write"])
        self.assertEqual(turn["gm"], GM)
        self.assertIn("courier", turn["d"]["clocks"])
        hot.validate_turn(turn)

    def test_author_affect_delivered_only_as_writer_context(self):
        from unittest.mock import patch
        from rpg_engine import author_affect
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        flow.prepare_dialogue(AT)
        candidate = {"notice": "Perspective only", "background": [],
                     "relationship": [], "carryover": [{"id": "example"}]}
        with patch.object(author_affect, "for_scene", return_value=candidate) as recall:
            with patch.object(models, "call", wraps=models.call) as call:
                turn = flow.write(outcome="Шики кивнул.")
        recall.assert_called_once()
        _, _, _, payload = call.call_args.args
        self.assertEqual(payload["literary_memory"]["author_affect"], candidate)
        self.assertNotIn("author_affect", turn)
        self.assertNotIn("author_affect", payload["shared_game_context"])
        self.assertEqual(turn["gm"], GM)

    def test_author_attention_delivered_only_as_writer_context(self):
        from unittest.mock import patch
        from rpg_engine import author_attention
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        flow.prepare_dialogue(AT)
        candidate = {"notice": "Association only", "focus": [{"id": "example"}],
                     "peripheral": [], "semantic": "not_requested"}
        with patch.object(author_attention, "for_scene", return_value=candidate) as recall:
            with patch.object(models, "call", wraps=models.call) as call:
                turn = flow.write(outcome="Шики кивнул.")
        recall.assert_called_once()
        _, _, _, payload = call.call_args.args
        self.assertEqual(payload["literary_memory"]["author_attention"], candidate)
        self.assertNotIn("author_attention", turn)
        self.assertNotIn("author_attention", payload["shared_game_context"])
        self.assertEqual(turn["gm"], GM)

    def test_live_writer_receives_shared_rules_state_skill_examples_and_ages(self):
        from unittest.mock import patch
        from rpg_engine import agent_prompts
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        flow.ctx.nxt["ages"] = {"Мугами Шики": "42", "Нори": "44"}
        flow.prepare_dialogue(AT)
        with patch.object(models, "call", wraps=models.call) as call:
            turn = flow.write(outcome="Шики кивнул.")
        _, stage, prompt, payload = call.call_args.args
        self.assertEqual(stage, "write")
        self.assertIn("Автор интерактивного романа", prompt)
        self.assertIn("Реплики Шики принадлежат игроку", prompt)
        self.assertIn(agent_prompts.SILENT, prompt)
        from rpg_engine import author_direction, project_context
        direction = author_direction.context(project_context.ROOT)
        self.assertIn("npr-author-direction/1", direction)
        self.assertIn(direction, prompt)
        for path in project_context.paths(flow.ctx.nxt):
            self.assertIn(f"=== {path} ===", prompt)
            self.assertIn((project_context.ROOT / path).read_text(encoding="utf-8"), prompt)
        shared = payload["shared_game_context"]
        self.assertEqual(shared["NEXT"], flow.ctx.nxt)
        self.assertEqual(shared["GM_BRIEF"], flow.ctx.brief)
        self.assertEqual(shared["PLAYER_CORRECTIONS"],
                         project_context.snapshot(flow.ctx)["PLAYER_CORRECTIONS"])
        self.assertNotIn("Скрытый ход", repr(shared))
        self.assertIn("classic", payload["literary_memory"]["literary_examples"])
        self.assertIn("game", payload["literary_memory"]["literary_examples"])
        self.assertIn("Технологический канон мира шиноби", payload["literary_memory"]["world_context"]["general"])
        self.assertEqual(payload["literary_memory"]["established_ages"]["Нори"], "44")
        self.assertTrue(payload["routine_continuation"])
        self.assertEqual(payload["scene_context"]["dialogue"]["Шики"], "нет заявленной реплики")
        self.assertEqual(payload["scene_context"]["preceding_scene"]["turn"], OLD)
        self.assertEqual(payload["scene_context"]["preceding_scene"]["text"], PREVIOUS)
        self.assertEqual(payload["scene_context"]["preceding_scene"]["relation"], "same_scene")
        self.assertEqual(models.stages, ["write"])
        self.assertEqual(turn["gm"], GM)

    def test_deep_play_preserves_full_reasoning_path(self):
        from unittest.mock import patch
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        flow.prepare_dialogue(AT)
        with patch.object(models, "call", wraps=models.call) as call:
            flow.write(outcome="Шики кивнул.", writer_effort="deep",
                       literary_focus="intimate")
        payload = call.call_args.args[3]
        self.assertFalse(payload["routine_continuation"])
        self.assertIn("L4", payload["literary_memory"]["literary_examples"]["classic"])
        self.assertEqual(models.stages, ["write"])

    def test_world_context_scopes_founded_infrastructure_to_place_and_time(self):
        from rpg_engine.writer_memory import WriterMemory
        flow = LiveTurn(isolated.Context(self.root), Models(), PLAYER)
        memory = WriterMemory(flow.ctx, flow.sources)
        flow.ctx.nxt["cursor"] = "s42.text.059"
        self.assertNotIn("local", memory.world_context("Футигакурэ, госпиталь"))
        self.assertIn("19.04.1305", memory.world_context("Футигакурэ, госпиталь")["chronology"])
        flow.ctx.nxt["cursor"] = "s48.text.033"
        local = memory.world_context("Футигакурэ, дом красильщика")
        self.assertIn("s43.text.022", local["local"])
        self.assertIn("водоснабжение, электричество, связь", local["local"])
        self.assertIn("канализац", local["local"])
        self.assertIn("151 день", local["chronology"])
        self.assertIn("19.08.1305", local["chronology"])
        self.assertNotIn("local", memory.world_context("Коноха"))

    def test_live_echo_reaches_writer_with_primary_source(self):
        from unittest.mock import patch
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        flow.ctx.nxt["echo"] = {"kind": "эпизод", "from": OLD, "what": "Папка", "echoes": "папка"}
        flow.prepare_dialogue(AT)
        with patch.object(models, "call", wraps=models.call) as call:
            turn = flow.write(outcome="Шики кивнул.")
        payload = call.call_args.args[3]
        self.assertEqual(payload["echo"]["primary"]["gm"], PREVIOUS)
        self.assertEqual(models.stages, ["write"])
        self.assertEqual(turn["gm"], GM)

    def test_live_keeper_consultation_is_local(self):
        from rpg_engine.agent_network import Network
        models = Models()
        flow = LiveTurn(isolated.Context(self.root), models, PLAYER)
        result = Network(flow.ctx, models, flow.sources).ask("writer", {
            "target": "keeper", "query": "папка", "turns": [OLD], "actors": ["nori"]})
        self.assertEqual(result["from"], "memory")
        self.assertIn(OLD, result["memory"]["sources"])
        self.assertEqual(models.stages, [])

    def test_dialogue_uses_one_writer_call_and_normal_admission(self):
        flow = self.flow()
        flow.prepare_dialogue(AT)
        turn = flow.write(outcome="Шики кивнул.")
        self.assertEqual(self.models.stages, ["write"])
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(turn["review"]["agency"]["units"], ["done"])
        self.assertEqual(turn["d"]["cast"]["nori"]["state"], "Папка на коленях.")
        self.assertNotIn("absent", turn["d"]["cast"])
        self.assertEqual(turn["d"]["scene"]["present"], ["nori"])


    def test_ordinary_dialogue_does_not_depend_on_remote_reviewer(self):
        flow = self.flow()
        flow.prepare_dialogue(AT)
        self.models.failure = "scene_review"
        turn = flow.write(outcome="Шики кивнул.")
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(self.models.stages, ["write"])
        hot.validate_turn(turn)

    def test_review_patches_only_the_error_and_refreshes_memory(self):
        class Reviewer(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "write":
                    answer["scene"] = GM.replace("Шики кивнул.", "— Да, — сказал Шики и кивнул.")
                if stage == "scene_review":
                    answer["edits"] = [{"old": "— Да, — сказал Шики и кивнул.",
                                        "new": "Шики кивнул.", "source": "player",
                                        "evidence": "#киваю#", "reason": "Незаявленная реплика"}]
                return answer
        models = Reviewer()
        flow = Turn(isolated.Context(self.root), models, PLAYER)
        flow.prepare_dialogue(AT)
        turn = flow.write(outcome="Шики кивнул.", fact_review=True)
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(models.stages, ["write", "scene_review", "extract"])
        self.assertEqual(turn["review"]["agency"]["scene_sha"], sha_text(GM))
        self.assertEqual(turn["line"], "Нори удерживает экземпляр.")

    def test_review_provider_failure_preserves_draft_without_admission(self):
        from rpg_engine.turn_agents import ReviewDraft
        flow = self.flow()
        flow.prepare_dialogue(AT)
        self.models.failure = "scene_review"
        with self.assertRaises(ReviewDraft) as caught:
            flow.write(outcome="Шики кивнул.", fact_review=True)
        self.assertEqual(caught.exception.gm, GM)
        self.assertEqual(isolated.current(self.root)[0]["cursor"], OLD)
        self.models.failure = None
        turn = flow.review_and_finish(caught.exception.gm, caught.exception.projection,
                                      caught.exception.writer_input)
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(self.models.stages, ["write", "scene_review", "scene_review"])


    def test_reviewed_routine_resume_keeps_exact_prose_without_model_calls(self):
        flow = Turn(isolated.Context(self.root), self.models, "Дальше по игре")
        flow.prepare_dialogue(AT)
        gm = "**16 сентября 1305 года · 15:02**\n\nНори придерживает папку.\n\n**Ход Шики.**"
        self.assertEqual(player_gate.units(flow.player), [])
        turn = flow.review_and_finish(gm, None, {})
        self.assertEqual(turn["gm"], gm)
        self.assertTrue(turn["review"]["memory_pending"])
        self.assertEqual(turn["review"]["agency"]["units"], [])
        self.assertEqual(turn["d"]["scene"]["present"], ["nori"])
        self.assertEqual(self.models.stages, [])
        hot.validate_turn(turn)

    def test_reviewed_resume_with_explicit_action_cannot_defer_required_extraction(self):
        from rpg_engine.turn_agents import ReviewDraft
        flow = self.flow()
        flow.prepare_dialogue(AT)
        self.models.failure = "extract"
        with self.assertRaises(ReviewDraft) as caught:
            flow.review_and_finish(GM, None, {"scene_context": {}})
        self.assertIsNone(caught.exception.projection)
        self.assertEqual(self.models.stages, ["extract"])
        self.assertEqual(caught.exception.gm, GM)

    def test_auxiliary_projection_does_not_destroy_scene(self):
        class BrokenMemory(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "write":
                    answer["projection"]["delta"] = {"scene": {"present": "bad roster"}}
                    answer["projection"]["line"] = "x" * 10000
                return answer
        models = BrokenMemory()
        flow = Turn(isolated.Context(self.root), models, PLAYER)
        flow.prepare_dialogue(AT)
        turn = flow.write(outcome="Шики кивнул.")
        self.assertEqual(turn["gm"], GM)
        self.assertTrue(turn["review"]["memory_pending"])
        self.assertEqual(models.stages, ["write"])
        self.assertEqual(turn["d"]["scene"]["present"], ["nori"])
        hot.validate_turn(turn)

    def test_writer_cast_array_only_normalizes_known_unambiguous_state_pairs(self):
        flow = self.flow()
        flow.prepare_dialogue(AT)
        row = {"actor": "nori", "state": "Смотрит в окно."}
        def cast(rows, states=None):
            return flow._clean_writer_projection(
                {"delta": {"cast": rows}, "states": states or {}}, ["nori"])["delta"]["cast"]
        self.assertEqual(cast([row]), {"nori": {"state": row["state"]}})
        self.assertEqual(cast([row, row]), [row, row])
        self.assertEqual(cast([row], {"nori": "Спит."}), [row])
        other = {**row, "actor": "unknown"}
        self.assertEqual(cast([other]), [other])

    def test_network_peer_query_uses_read_only_history(self):
        from rpg_engine.agent_network import Network
        from rpg_engine.agent_api import PeerQuestion
        class Peer(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                if stage == "advise":
                    self.stages.append(stage)
                    assert role == "keeper"
                    assert OLD in data["sources"]
                    assert not kwargs
                    return {"answer": "Папка была у Нори.", "sources": [OLD, "s01.text.999"],
                            "uncertainty": ""}
                return super().call(role, stage, prompt, data, **kwargs)
        model = Peer()
        flow = Turn(isolated.Context(self.root), model, PLAYER)
        network = Network(flow.ctx, model, flow.sources, legacy_keeper=True)
        request = {"target": "keeper", "query": "папка", "turns": [OLD], "actors": ["nori"]}
        before = (self.root / hot.TURN_PATH).read_bytes()
        reply = network.ask("writer", request)
        self.assertEqual(reply["sources"], [OLD])
        self.assertEqual(model.stages, ["advise"])
        with self.assertRaises(PeerQuestion):
            network.ask("writer", {**request, "target": "gpt"})
        network.gpt_answer = "Положение не менялось."
        self.assertEqual(network.ask("writer", {**request, "target": "gpt"})["answer"], network.gpt_answer)
        self.assertEqual((self.root / hot.TURN_PATH).read_bytes(), before)

    def test_writer_gets_character_memory_and_arbitrary_prior_source(self):
        from rpg_engine.writer_memory import WriterMemory
        flow = self.flow()
        flow.ctx.world["shiki"]["home"] = "Дом семьи у реки."
        family = self.root / "memory/npc/karin.md"
        family.write_text("# Карин\n\n## Постоянное\n- родство: жена Шики. [s46.text.073]\n", encoding="utf-8")
        card = self.root / "memory/npc/nori.md"
        card.write_text("# Нори\n\n## Характер\n- голос: сухой.\n", encoding="utf-8")
        older = "s02.text.001"
        folder = self.root / "archive"
        folder.mkdir(exist_ok=True)
        prose = "**Дата**\n\nСемья у реки.\n\n**Ход Шики.**"
        (folder / "session-002-turns.jsonl").write_text(json.dumps({
            "id": older, "kind": "play", "at": "0001-01-01T10:00:00", "gm": prose,
            "player": "Смотрю", "place": "Дом"}, ensure_ascii=False) + "\n", encoding="utf-8")
        memory = WriterMemory(flow.ctx, flow.sources)
        packet = memory.initial(["nori"], "Домой")
        self.assertEqual(packet["current_shiki"]["home"], "Дом семьи у реки.")
        self.assertIn("жена Шики", repr(packet["family"]))
        self.assertIn("голос: сухой", packet["people"]["nori"]["card"])
        self.assertNotIn("Скрытый ход", repr(packet))
        source = memory.lookup({"query": "семья реки", "turns": [older], "actors": ["karin"]})
        self.assertEqual(source["sources"][older]["gm"], prose)
        self.assertIn(older, flow.sources)

    def test_dialogue_cannot_cross_clock_or_open_reaction(self):
        flow = self.flow()
        flow.ctx.world.setdefault("offscreen", {}).setdefault("clocks", {})["deadline"] = {
            "what": "Отправить письмо", "due": END}
        with self.assertRaises(NeedsArbitration):
            flow.prepare_dialogue(END)
        flow.ctx.nxt["reaction_window"] = {"id": OLD}
        with self.assertRaises(NeedsArbitration):
            flow.prepare_dialogue(AT)
        self.assertEqual(self.models.stages, [])

    def test_chat_arbitration_hands_the_locked_scene_to_deepseek(self):
        flow = self.flow()
        prepared = flow.prepare()
        self.assertEqual(prepared["finish_input"], "arbitration")
        self.assertEqual(self.models.stages, ["recall"])
        scene = flow.arbitrate(self.models.arbitration())
        accepted = flow.write(scene)
        self.assertEqual(self.models.stages, ["recall", "write", "scene_review"])
        self.assertEqual(accepted["gm"], GM)
        self.assertIn("courier", accepted["d"]["clocks"])

    def test_duplicate_unrequested_evidence_does_not_block_prose(self):
        class Keeper(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["evidence"] = [{"id": "noise", "quote": "Шики кивнул."}] * 2
                return answer

        models = Keeper()
        flow = Turn(isolated.Context(self.root), models, PLAYER)
        self.settle(flow)
        self.assertEqual(flow.finish(GM)["gm"], GM)
        self.assertEqual(models.stages, ["recall", "extract"])

    def test_prepare_revise_and_save_with_independent_clock(self):
        before = (self.root / hot.TURN_PATH).read_bytes()
        flow = self.flow()
        packet = flow.prepare()
        self.assertEqual(packet["roles"], {"arbiter": "GPT", "writer": "GPT", "keeper": "GPT"})
        self.assertNotIn("chapter", packet)
        writer = flow.arbitrate(self.models.arbitration())
        self.assertIn("Ноет плечо", writer["shiki"])
        self.assertIn(PREVIOUS, writer["episode"].values())
        self.assertNotIn("Скрытый мотив", repr(writer))
        revised = flow.revise(self.models.arbitration(revised=True))
        self.assertEqual(revised["acts"], ["Нори придерживает папку"])
        with self.assertRaises(ValueError):
            flow.revise("Второй пересчёт")
        turn = flow.finish(GM)
        self.assertEqual((turn["player"], turn["gm"], turn["chat"]), (PLAYER, GM, "new"))
        self.assertIn("courier", turn["d"]["clocks"])
        self.assertEqual(before, (self.root / hot.TURN_PATH).read_bytes())

        git(self.root, "init", "-b", "game-state/shiki")
        git(self.root, "config", "user.email", "npr-test@example.invalid")
        git(self.root, "config", "user.name", "NPR test")
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "fixture")
        remote = self.root.parent / "remote"
        git(self.root, "clone", "--bare", str(self.root), str(remote))
        git(self.root, "remote", "add", "origin", str(remote))
        head = git(self.root, "rev-parse", "HEAD").decode().strip()
        with snapshot(self.root, head) as state:
            saved = publish(state, head, self.nxt["turn_file"], turn)
            self.assertEqual(saved["gm"], GM)
        with snapshot(self.root, head) as state:
            with self.assertRaises(Conflict):
                different = {**turn, "gm": GM + " "}
                publish(state, head, self.nxt["turn_file"], different)
        git(self.root, "fetch", "origin", "game-state/shiki")
        git(self.root, "reset", "--hard", "FETCH_HEAD")
        self.assertEqual(hot.fold(self.root)["errors"], [])
        self.assertEqual(hot.check(self.root)["ok"], True)
        projected = agent_memory.candidates(self.root, {"nori"}, set(), {}, cursor=NEW)
        self.assertEqual(projected[0]["text"], "Экземпляр остаётся у Нори")
        next_context = isolated.Context(self.root)
        self.assertEqual(next_context.nxt["cursor"], NEW)
        self.assertIn(GM, next_context.episode.recent.values())

    def test_retry_reuses_the_prose_and_rejects_foreign_source(self):
        flow = self.flow()
        self.settle(flow)
        self.models.malformed = True
        accepted = flow.finish(GM)
        self.assertEqual(accepted["gm"], GM)
        self.assertEqual(self.models.stages, ["recall", "extract", "repair_memory"])
        broken = copy.deepcopy(accepted)
        broken["gm"] += "\nДругой текст."
        with self.assertRaises(ValueError):
            hot.validate_turn(broken)
        with self.assertRaises(ValueError):
            agent_memory.pack(accepted, [fact("belief", "Ошибочно", "s01.text.001")], {})

    def test_author_packet_has_an_open_reaction_and_no_premature_wound(self):
        class Battle(Models):
            def arbitration(self, *, revised=False):
                answer = super().arbitration(revised=revised)
                answer["d"]["fight"] = {
                        "start": {"id": "yard"},
                        "foes": {"enemy": {"name": "Противник", "rank": "jonin"}},
                        "reaction": {"open": {"id": NEW, "perception": "Движение в дверях",
                            "position": "Шики возле стола", "window": "Шики успевает ответить",
                            "attacks": [{"key": "a", "by": "enemy", "skill": "taijutsu",
                                         "threat": "противник начал движение", "risk": "рана"}]}},
                    }
                answer["d"]["cast"] = {"nori": {"state": "Предложенная реакция арбитра"},
                                           "courier": {"state": "Независимо отправил письмо"}}
                return answer

        flow = Turn(isolated.Context(self.root), Battle(), PLAYER)
        visible = self.settle(flow)
        self.assertIn("успевает ответить", visible["reaction"]["window"])
        self.assertNotIn("wounds", flow.outcome["d"]["fight"])
        turn = flow.finish(GM)
        self.assertEqual(turn["d"]["cast"]["nori"]["state"], "Папка на коленях.")
        self.assertEqual(turn["d"]["cast"]["courier"]["state"], "Независимо отправил письмо")
        self.assertNotIn("wounds", turn["d"]["fight"])

    def test_no_external_inspector_and_new_npc_initiative(self):
        class Keeper(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                if stage == "extract":
                    assert "suggestion" not in data and role == "keeper"
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["facts"].append(fact("intent", "Нори собирается зайти к знакомой", NEW))
                return answer

        models = Keeper()
        flow = Turn(isolated.Context(self.root), models, PLAYER)
        self.settle(flow)
        prose = GM.replace("Экземпляр пока остался у Нори.", "Экземпляр пока остался у Нори. Нори сказала, что зайдёт к знакомой.")
        turn = flow.finish(prose)
        self.assertEqual(turn["gm"], prose)
        self.assertEqual(models.stages, ["recall", "extract"])
        self.assertEqual(turn["agent_memory"]["facts"][-1]["kind"], "intent")

    def test_contradiction_requires_two_sources_and_review_cannot_rewrite_clock(self):
        class NoisyProviders(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["facts"].extend([
                        fact("belief", "Кто-то считает, что письмо уже отправлено.", NEW),
                        fact("contradiction", "Нет отдельного подтверждения отправки.", NEW),
                    ])
                    answer["patch"] = [
                        {"field": "clocks", "value_json": json.dumps({"courier": {"done": "Переписанный исход"}})},
                        {"field": "cast", "value_json": json.dumps({"nori": {"knows+": ["Письмо отправилось."]}})},
                    ]
                return answer

        flow = Turn(isolated.Context(self.root), NoisyProviders(), PLAYER)
        self.settle(flow)
        turn = flow.finish(GM)
        self.assertEqual(turn["d"]["clocks"]["courier"]["done"], "Курьер независимо отправил письмо.")
        self.assertNotIn("knows+", turn["d"]["cast"]["nori"])
        facts = turn["agent_memory"]["facts"]
        self.assertEqual([row["kind"] for row in facts], ["action", "belief"])
        self.assertEqual(facts[1]["status"], "uncertain")
        self.assertIsNone(facts[1]["holder"])

    def test_unsupported_memory_is_dropped_without_rejecting_prose(self):
        class NoisyKeeper(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["facts"].append(fact("action", "Старая передача папки", OLD))
                    foreign = fact("fact", "Чужой источник", NEW)
                    foreign["sources"].append("s01.text.001")
                    answer["facts"].append(foreign)
                return answer

        models = NoisyKeeper()
        flow = Turn(isolated.Context(self.root), models, PLAYER)
        self.settle(flow)
        turn = flow.finish(GM)
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(turn["agent_memory"]["facts"], [fact("action", "Экземпляр остаётся у Нори", NEW)])
        self.assertEqual(models.stages, ["recall", "extract"])

    def test_unavailable_model_does_not_save(self):
        flow = self.flow()
        self.models.failure = "recall"
        with self.assertRaises(ProviderUnavailable):
            flow.prepare()
        self.assertEqual(self.models.stages, ["recall"])
        self.models.failure = None
        self.settle(flow)
        self.models.failure = "extract"
        with self.assertRaises(ProviderUnavailable):
            flow.finish(GM)
        self.assertEqual(isolated.current(self.root)[0]["cursor"], OLD)

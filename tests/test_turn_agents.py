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
from rpg_engine.turn_agents import AuthorRevision, Turn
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
        self.author = False
        self.malformed = False

    def call(self, role, stage, prompt, data, **kwargs):
        self.stages.append(stage)
        if stage == self.failure:
            raise ProviderUnavailable(role, "rate limited")
        if stage == "recall":
            return {"facts": [fact("condition", "У Нори папка.", OLD)]}
        if stage in ("arbitrate", "revise"):
            acts = ["Нори ждёт"] if stage == "arbitrate" else ["Нори придерживает папку"]
            return {"at": END, "place": "Кабинет",
                    "d": {"scene": {"present": ["nori"], "positions": "У стола"},
                          "clocks": {"courier": {"done": "Курьер независимо отправил письмо."}}},
                    "decision": {"result": "Шики кивнул", "change": "Разговор продолжается",
                                 "acts": acts, "cause": "Скрытый мотив",
                                 "interventions": [], "disclosures": []},
                    "visible": {"setting": "Папка у Нори.", "shiki": "Ноет плечо.", "senses": "Шорох бумаги.",
                                "people": [], "boundary": "Разговор открыт.", "history": []},
                    "suggestion": "Нори придерживает папку"}
        if stage in ("extract", "repair_memory"):
            return {"line": "Нори удерживает экземпляр.",
                    "situation": "Шики кивнул у стола. Экземпляр остался у Нори.",
                    "states": {"nori": "Папка на коленях."},
                    "facts": [fact("action", "Экземпляр остаётся у Нори", NEW)]}
        if self.author:
            return {"status": "author", "scope": "player_will", "actor": "shiki",
                    "quote": "Шики кивнул.", "issue": "Изменилось решение Шики."}
        if self.malformed and stage == "submit_review":
            return {"status": "accept", "units": [], "evidence": {}, "delta": {}}
        return {"status": "accept", "units": ["done"], "evidence": {}, "delta": {}, "memory": []}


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

    def test_prepare_revise_and_save_with_independent_clock(self):
        before = (self.root / hot.TURN_PATH).read_bytes()
        flow = self.flow()
        writer = flow.prepare()
        self.assertIn("Ноет плечо", writer["shiki"])
        self.assertIn(PREVIOUS, writer["episode"].values())
        self.assertNotIn("Скрытый мотив", repr(writer))
        revised = flow.revise("Нори придерживает папку. Реплики и ожидание решает автор.")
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

    def test_retry_reuses_gpt_prose_and_rejects_foreign_source(self):
        flow = self.flow()
        flow.prepare()
        self.models.malformed = True
        accepted = flow.finish(GM)
        self.assertEqual(accepted["gm"], GM)
        self.assertEqual(self.models.stages.count("repair_review"), 1)
        broken = copy.deepcopy(accepted)
        broken["gm"] += "\nДругой текст."
        with self.assertRaises(ValueError):
            hot.validate_turn(broken)
        with self.assertRaises(ValueError):
            agent_memory.pack(accepted, [fact("belief", "Ошибочно", "s01.text.001")], {})

    def test_author_packet_has_an_open_reaction_and_no_premature_wound(self):
        class Battle(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "arbitrate":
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
        visible = flow.prepare()
        self.assertIn("успевает ответить", visible["reaction"]["window"])
        self.assertNotIn("wounds", flow.outcome["d"]["fight"])
        turn = flow.finish(GM)
        self.assertEqual(turn["d"]["cast"]["nori"]["state"], "Папка на коленях.")
        self.assertEqual(turn["d"]["cast"]["courier"]["state"], "Независимо отправил письмо")
        self.assertNotIn("wounds", turn["d"]["fight"])

    def test_editor_never_receives_optional_npc_direction(self):
        class Editor(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                if stage.startswith("submit_review"):
                    self.stages.append(stage)
                    if "outcome" in data or "suggestion" in data:
                        raise AssertionError("The writer's creative directions reached the technical gate")
                    return {"status": "author", "scope": "player_will", "actor": "nori",
                            "quote": "Экземпляр пока остался у Нори.", "issue": "Инициатива Нори."}
                return super().call(role, stage, prompt, data, **kwargs)

        flow = Turn(isolated.Context(self.root), Editor(), PLAYER)
        flow.prepare()
        self.assertEqual(flow.finish(GM)["gm"], GM)

    def test_contradiction_requires_two_sources_and_review_cannot_rewrite_clock(self):
        class NoisyProviders(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["facts"].extend([
                        fact("belief", "Кто-то считает, что письмо уже отправлено.", NEW),
                        fact("contradiction", "Нет отдельного подтверждения отправки.", NEW),
                    ])
                if stage == "submit_review":
                    answer["delta"]["clocks"] = {"courier": {"done": "Переписанный исход"}}
                    answer["delta"]["cast"] = {"nori": {"knows+": ["Письмо отправилось."]}}
                return answer

        flow = Turn(isolated.Context(self.root), NoisyProviders(), PLAYER)
        flow.prepare()
        turn = flow.finish(GM)
        self.assertEqual(turn["d"]["clocks"]["courier"]["done"], "Курьер независимо отправил письмо.")
        self.assertNotIn("knows+", turn["d"]["cast"]["nori"])
        facts = turn["agent_memory"]["facts"]
        self.assertEqual([row["kind"] for row in facts], ["action", "belief"])
        self.assertEqual(facts[1]["status"], "uncertain")
        self.assertIsNone(facts[1]["holder"])

    def test_memory_review_corrects_modality_and_rejects_replayed_action(self):
        class Reviewer(Models):
            def call(self, role, stage, prompt, data, **kwargs):
                answer = super().call(role, stage, prompt, data, **kwargs)
                if stage == "extract":
                    answer["facts"].append(fact("action", "Шики уже передал папку", NEW))
                if stage == "submit_review":
                    assert data["memory_candidates"][1]["text"] == "Шики уже передал папку"
                    answer["memory"] = [
                        {"index": 0, "decision": "clarify", "kind": "condition",
                         "status": "current", "text": "Папка у Нори"},
                        {"index": 1, "decision": "omit"},
                    ]
                return answer

        flow = Turn(isolated.Context(self.root), Reviewer(), PLAYER)
        flow.prepare()
        turn = flow.finish(GM)
        self.assertEqual(turn["gm"], GM)
        self.assertEqual(turn["agent_memory"]["facts"], [fact("condition", "Папка у Нори", NEW)])

    def test_unavailable_model_and_author_revision_are_not_saved(self):
        flow = self.flow()
        self.models.failure = "recall"
        with self.assertRaises(ProviderUnavailable):
            flow.prepare()
        self.assertEqual(self.models.stages, ["recall"])
        self.models.failure = None
        flow.prepare()
        self.models.author = True
        with self.assertRaises(AuthorRevision):
            flow.finish(GM)
        self.assertEqual(isolated.current(self.root)[0]["cursor"], OLD)

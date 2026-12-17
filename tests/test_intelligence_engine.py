import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpg_engine import agent_memory, benchmark, causal_plan, dream_keeper, npc_memory, will
from rpg_engine.agent_api import Models, ProviderUnavailable, sha_text
from tests.test_agent_api import Transport, answer
from tests.test_will import state


def causal(step):
    return {"step": step, "options": [
        {"requires": [{"scope": "own_fact", "key": "permission", "equals": "yes"}],
         "status": "fulfilled", "outcome": "Доступ получен."},
        {"requires": [{"scope": "own_fact", "key": "permission", "equals": "no"}],
         "status": "failed", "outcome": "Доступ отклонён."}]}


class CausalTests(unittest.TestCase):
    def setup_world(self):
        h = state()
        h["cursor"]["at"] = "0006-10-01T10:30:00"
        h["scene"]["present"] = ["shiki"]
        step = "Запросить доступ"
        h["_psyche"]["kadziura"]["intent"] = {"access": {"goal": "Доступ", "next": step,
                  "due": "0006-10-01T09:00:00", "causal": causal(step)}}
        return h

    def test_source_known_outcome_without_roll(self):
        h = self.setup_world()
        h["cast"]["kadziura"].update(facts={"permission": "yes"}, since={"facts.permission": "s04.text.043"})
        with patch.object(will, "_roll", side_effect=AssertionError("not a dice branch")):
            events = will.advance(h)
        self.assertEqual(events[0]["outcome"], "Доступ получен.")
        self.assertEqual(events[0]["status"], "fulfilled")
        self.assertEqual(events[0]["at"], h["cursor"]["at"])
        self.assertEqual(will.advance(h), [])

    def test_unknown_and_changed_step_do_not_resolve(self):
        h = self.setup_world()
        h["cast"]["kadziura"]["facts"] = {"permission": "yes"}
        self.assertEqual(will.advance(h), [])
        self.assertTrue(will.soon(h)[0]["review_required"])
        h["cast"]["kadziura"]["since"] = {"facts.permission": "s04.text.043"}
        h["_psyche"]["kadziura"]["intent"]["access"]["next"] = "Другой шаг"
        self.assertEqual(will.advance(h), [])
        self.assertIn("access", h["_psyche"]["kadziura"]["intent"])

    def test_intent_retains_structured_conditions(self):
        h = self.setup_world()
        profile = h["_psyche"]["kadziura"]
        npc_memory._intents(h, profile, {"access": {"causal": causal("Запросить доступ")}},
                            "s04.text.044", h["cursor"]["at"])
        self.assertEqual(profile["intent"]["access"]["causal"], causal("Запросить доступ"))
        npc_memory._intents(h, profile, {"access": {"causal": {"bad": True}}},
                            "s04.text.044", h["cursor"]["at"])
        self.assertEqual(will.advance(h), [])

    def test_own_knowledge_does_not_read_another_actor(self):
        h = self.setup_world()
        h["_npc_knowledge"] = {"other": [{"actor": "other", "claim": "Известен пароль", "source": "s04.text.043"}]}
        guard = {"scope": "own_knowledge", "key": "Известен пароль", "equals": True}
        self.assertIsNone(causal_plan.condition(h, "kadziura", guard))
        h["_npc_knowledge"]["kadziura"] = [{"actor": "kadziura", "claim": "Известен пароль", "source": "s04.text.043"}]
        self.assertIs(causal_plan.condition(h, "kadziura", guard), True)


def reading(ident, text="Папка на столе", digest=None):
    return {"turn": ident, "at": "0001-01-01T00:00:00", "kind": "condition",
            "status": "current", "text": text, "actors": ["nori"], "holder": None,
            "sources": [ident], "hashes": {ident: digest or sha_text(text)}}


class ProvenanceTests(unittest.TestCase):
    def test_stale_rows_do_not_consume_quota(self):
        rows = [reading(f"s01.text.{i:03d}", digest="0"*64) for i in range(1, 26)]
        good = reading("s01.text.030")
        selected, sources = agent_memory.verified_candidates(rows+[good, good],
                             lambda ident: (sha_text(good["text"]), {"gm": good["text"]}), limit=1)
        self.assertEqual(selected, [good])
        self.assertEqual(set(sources), {"s01.text.030"})

    def test_dream_groups_exact_readings_and_detects_amended_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "archive/agent-memory").mkdir(parents=True)
            ids = ["s01.text.001", "s01.text.002", "s01.text.003"]
            text = "Папка на столе"
            prose = [{"id": ident, "kind": "play", "gm": text} for ident in ids]
            journal = root / "archive/session-001-turns.jsonl"
            journal.write_text("".join(json.dumps(row)+"\n" for row in prose), encoding="utf-8")
            layers = []
            for ident in ids:
                fact = reading(ident)
                layer = {k: fact.pop(k) for k in ("turn", "at", "hashes")}
                layer["facts"] = [fact]
                layers.append(layer)
            (root / "archive/agent-memory/s001.jsonl").write_text(
                "".join(json.dumps(row)+"\n" for row in layers), encoding="utf-8")
            report = dream_keeper.build(root, 1)
            self.assertEqual(report["source_verified"], 3)
            self.assertEqual(len(report["equivalent_readings"][0]["evidence"]), 3)
            prose[-1]["gm"] = "Поправка"
            journal.write_text("".join(json.dumps(row)+"\n" for row in prose), encoding="utf-8")
            before = journal.read_bytes()
            report = dream_keeper.build(root, 1)
            self.assertEqual(report["source_verified"], 2)
            self.assertEqual(report["unresolved"][0]["turn"], ids[-1])
            self.assertEqual(journal.read_bytes(), before)


class EvaluationTests(unittest.TestCase):
    def test_call_budget_and_attempt_metrics(self):
        metrics = []
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0, "prompt_tokens": 10})])
        client = Models(metrics.append, opener=transport, call_limits={"keeper": 1})
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            client.call("keeper", "recall", "Recall", {"sources": {}})
            with self.assertRaises(ProviderUnavailable):
                client.call("keeper", "recall", "Recall", {"sources": {}})
        self.assertEqual(len(transport.requests), 1)
        calls = [m for m in metrics if m["stage"] == "provider_call"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["prompt_tokens"], 10)

    def test_metrics_dont_double_count_aggregate_events(self):
        report = benchmark.execution([
            {"nonce":"one", "stage":"provider_call", "status":"ok", "prompt_tokens":10},
            {"nonce":"one", "stage":"write", "prompt_tokens":10},
            {"nonce":"one", "stage":"execution_total", "status":"saved", "seconds":2},
            {"nonce":"two", "stage":"provider_call", "status":"error"}])
        self.assertEqual(report["provider_calls"], 2)
        self.assertEqual(report["usage"]["prompt_tokens"], {"known_total":10,"unknown_calls":1})
        self.assertEqual(report["incomplete"], 1)
        self.assertIsNone(report["cost_usd"])
        self.assertEqual(report["worker_latency"]["median_ms"], 2000)

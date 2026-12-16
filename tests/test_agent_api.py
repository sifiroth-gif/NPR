"""Role and billing constraints at the HTTP boundary."""
import io
import json
import unittest
from unittest.mock import patch

from rpg_engine import agent_api


class Transport:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request.full_url, json.loads(request.data), timeout))
        return io.BytesIO(json.dumps(next(self.replies)).encode())


def answer(text, *, status="stop", usage=None):
    return {"choices": [{"finish_reason": status, "message": {"content": text}}],
            "usage": usage or {}}


def tool_answer(name, arguments):
    return {"choices": [{"finish_reason": "tool_calls", "message": {
        "tool_calls": [{"function": {"name": name, "arguments": json.dumps(arguments)}}]
    }}]}


class ProviderTest(unittest.TestCase):
    def test_keeper_is_a_closed_zero_price_route(self):
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0})])
        metrics = []
        client = agent_api.Models(metrics.append, opener=transport)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            result = client.call("keeper", "recall", "JSON", {"sources": {"s47.text.018": {}}})
        self.assertEqual(result, {"facts": []})
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request["model"], "nvidia/nemotron-3.5-super-vl:free")
        self.assertFalse(request["provider"]["allow_fallbacks"])
        self.assertTrue(all(value == 0 for value in request["provider"]["max_price"].values()))
        self.assertFalse("models" in request)
        self.assertEqual(metrics[0]["cost_usd_reported"], 0)

    def test_arbitration_uses_a_typed_outcome_with_structured_world_delta(self):
        arguments = {"status": "resolved", "reason": "", "lookup": {},
                     "at": "1305-09-16T18:59:00", "place": "Кабинет",
                     "scene": {"present": ["shiki"], "positions": "У стола"},
                     "patch": [{"field": "heal", "value_json": '{"actor":"shiki"}'}],
                     "decision": {"result": "Угроза замечена", "interventions": [
                         {"id": "offer", "at": "1305-09-16T18:59:00", "mode": "delay",
                          "basis": "препятствие", "roll_json": '{"value":2}'}]},
                     "visible": {"boundary": "Начало реакции"}, "suggestion": {}}
        transport = Transport([tool_answer("record_arbitration", arguments)])
        client = agent_api.Models(opener=transport)
        facts = {"dice": [2, 19], "player": "x"}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = client.call("arbiter", "revise", "Arbitrate", facts, deliberate=True)
        self.assertEqual(result["d"], {"scene": {"present": ["shiki"], "positions": "У стола"},
                                       "heal": {"actor": "shiki"}})
        self.assertEqual(result["decision"]["interventions"][0]["roll"], {"value": 2})
        self.assertEqual(result["visible"]["boundary"], "Начало реакции")
        self.assertEqual(len(transport.requests), 1)
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://api.deepseek.com/beta/chat/completions")
        self.assertEqual(request["thinking"]["type"], "enabled")
        self.assertTrue(request["tools"][0]["function"]["strict"])
        self.assertEqual(request["tool_choice"]["function"]["name"], "record_arbitration")

    def test_incomplete_arbitration_is_rejected_before_state_changes(self):
        incomplete = tool_answer("record_arbitration", {"status": "resolved"})
        transport = Transport([incomplete, incomplete])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            with self.assertRaisesRegex(agent_api.ProviderUnavailable, "malformed structured arguments"):
                agent_api.Models(opener=transport).call("arbiter", "arbitrate", "Arbitrate", {})
        self.assertEqual(len(transport.requests), 2)

    def test_scene_review_uses_a_single_non_executable_envelope(self):
        arguments = {"status": "accept", "units": [], "evidence": [],
                     "patch": [{"field": "cast", "value_json": '{"nori":{"state":"У стола."}}'}],
                     "memory": [{"index": 0, "decision": "omit", "kind": "", "status": "", "text": ""}],
                     "scope": "none", "actor": "", "quote": "", "issue": ""}
        transport = Transport([tool_answer("record_review", arguments)])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("arbiter", "submit_review", "Review", {})
        self.assertEqual(result["delta"]["cast"]["nori"]["state"], "У стола.")
        self.assertEqual(result["memory"][0]["decision"], "omit")
        self.assertEqual(len(transport.requests), 1)
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://api.deepseek.com/beta/chat/completions")
        self.assertTrue(request["tools"][0]["function"]["strict"])
        self.assertEqual(request["tool_choice"]["function"]["name"], "record_review")

    def test_review_repairs_malformed_provider_json_with_identical_scene(self):
        valid = {"status": "accept", "units": [], "evidence": [], "patch": [], "memory": [],
                 "scope": "none", "actor": "", "quote": "", "issue": ""}
        broken = tool_answer("record_review", valid)
        broken["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = '{"bad":'
        transport = Transport([broken, tool_answer("record_review", valid)])
        data = {"scene": 'Дословная сцена и "реплика".'}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            review = agent_api.Models(opener=transport).call("arbiter", "submit_review", "Review", data)
        self.assertEqual(review["memory"], [])
        self.assertEqual(len(transport.requests), 2)
        retry = json.loads(transport.requests[1][1]["messages"][1]["content"])
        self.assertEqual(retry["scene"], data["scene"])
        self.assertNotIn("prior_arguments", retry)

    def test_keeper_invalid_output_cannot_trigger_a_paid_retry(self):
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0.1})])
        client = agent_api.Models(opener=transport)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with self.assertRaises(agent_api.ProviderUnavailable):
                client.call("keeper", "recall", "JSON", {"sources": {}})
        self.assertEqual(len(transport.requests), 1)

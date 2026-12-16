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

    def test_arbiter_recovers_blank_json_exactly_once_using_same_data(self):
        transport = Transport([answer(" "), answer('{"blocked":true}')])
        client = agent_api.Models(opener=transport)
        facts = {"dice": [2, 19], "player": "x"}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = client.call("arbiter", "revise", "JSON", facts, deliberate=True)
        self.assertEqual(result, {"blocked": True})
        self.assertEqual(len(transport.requests), 2)
        first, retry = [row[1] for row in transport.requests]
        self.assertEqual(first["messages"][1], retry["messages"][1])
        self.assertEqual(first["thinking"]["type"], "enabled")

    def test_keeper_invalid_output_cannot_trigger_a_paid_retry(self):
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0.1})])
        client = agent_api.Models(opener=transport)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with self.assertRaises(agent_api.ProviderUnavailable):
                client.call("keeper", "recall", "JSON", {"sources": {}})
        self.assertEqual(len(transport.requests), 1)

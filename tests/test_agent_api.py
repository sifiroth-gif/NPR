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
    def test_batch_deduplicates_distinct_lookups_and_keeps_native_prose_length(self):
        def query(text):
            return tool_answer("read_memory", {"turns": [], "actors": [], "query": text})
        batch = query("брат")
        calls = batch["choices"][0]["message"]["tool_calls"]
        calls.extend([calls[0], query("сестра")["choices"][0]["message"]["tool_calls"][0]])
        transport = Transport([batch, tool_answer("record_scene", {"scene": "Сцена."})])
        seen = []
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call(
                "writer", "write", "Write", {}, memory_lookup=lambda q: seen.append(q["query"]))
        self.assertEqual(seen, ["брат", "сестра"])
        self.assertEqual(result["scene"], "Сцена.")
        self.assertNotIn("max_tokens", transport.requests[0][1])
        self.assertIn("memory_results", transport.requests[1][1]["messages"][1]["content"])

    def test_complete_json_without_tool_is_not_regenerated(self):
        transport = Transport([answer(json.dumps({"scene": "Текст."}))])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call(
                "writer", "write", "Write", {}, memory_lookup=lambda _: {})
        self.assertEqual(result["scene"], "Текст.")
        self.assertEqual(len(transport.requests), 1)

    def test_keeper_is_a_closed_zero_price_route(self):
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0})])
        metrics = []
        client = agent_api.Models(metrics.append, opener=transport)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            result = client.call("keeper", "recall", "JSON", {"sources": {"s47.text.018": {}}})
        self.assertEqual(result, {"facts": []})
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request["model"], "nvidia/nemotron-3-ultra-550b-a55b:free")
        self.assertFalse(request["provider"]["allow_fallbacks"])
        self.assertTrue(all(value == 0 for value in request["provider"]["max_price"].values()))
        self.assertFalse("models" in request)
        self.assertEqual(metrics[0]["cost_usd_reported"], 0)

    def test_writer_uses_one_fast_deepseek_call_and_preserves_prose(self):
        prose = 'Шики кивнул.\n\n**Ход Шики.**\n'
        arguments = {"scene": prose, "line": "Кивнул.", "situation": "У стола.",
                     "positions": "", "states": [], "facts": [], "units": ["done"],
                     "evidence": [], "patch": []}
        transport = Transport([tool_answer("record_scene", arguments)])
        client = agent_api.Models(opener=transport)
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = client.call("writer", "write", "Write", {"player": "Киваю."})
        self.assertEqual(result["scene"], prose)
        self.assertEqual(result["projection"]["units"], ["done"])
        self.assertEqual(len(transport.requests), 1)
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://api.deepseek.com/beta/chat/completions")
        self.assertEqual(request["model"], "deepseek-flash")
        self.assertEqual(request["thinking"]["type"], "disabled")
        self.assertEqual(request["tool_choice"]["function"]["name"], "record_scene")

    def test_live_author_uses_high_thinking_and_keeps_lookup_exchange(self):
        lookup = tool_answer("read_memory", {"turns": [], "actors": [], "query": "семья"})
        msg = lookup["choices"][0]["message"]
        msg["reasoning_content"] = "private reasoning"
        msg["tool_calls"][0].update(id="call_1", type="function")
        transport = Transport([lookup, tool_answer("record_scene", {"scene": "Сцена."})])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport, game_only=True).call(
                "writer", "write", "Write", {}, memory_lookup=lambda _: {"answer": "Источник"})
        self.assertEqual(result["scene"], "Сцена.")
        first, follow = [request[1] for request in transport.requests]
        self.assertEqual(first["thinking"]["type"], "enabled")
        self.assertEqual(first["reasoning_effort"], "high")
        self.assertNotIn("max_tokens", first)
        self.assertEqual(follow["messages"][2]["reasoning_content"], "private reasoning")
        self.assertEqual(follow["messages"][3]["tool_call_id"], "call_1")
        self.assertIn("Источник", follow["messages"][3]["content"])

    def test_plain_continuation_uses_fast_mode_with_native_memory(self):
        lookup = tool_answer("read_memory", {"turns": [], "actors": [], "query": "семья"})
        lookup["choices"][0]["message"]["tool_calls"][0].update(id="call_fast", type="function")
        transport = Transport([lookup, tool_answer("record_scene", {"scene": "Сцена."})])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport, game_only=True).call(
                "writer", "write", "All rules", {"routine_continuation": True},
                memory_lookup=lambda _: {"answer": "Источник"})
        self.assertEqual(result["scene"], "Сцена.")
        first, follow = [request[1] for request in transport.requests]
        self.assertEqual(first["thinking"]["type"], "disabled")
        self.assertNotIn("reasoning_effort", first)
        self.assertNotIn("max_tokens", first)
        self.assertEqual(follow["messages"][0]["content"], "All rules")
        self.assertEqual(follow["messages"][3]["tool_call_id"], "call_fast")
        self.assertNotIn("reasoning_content", follow["messages"][2])
        self.assertIn("Источник", follow["messages"][3]["content"])

    def test_writer_can_read_memory_before_finishing(self):
        arguments = {"scene": "Сцена.", "line": "Событие.", "situation": "У стола.",
                     "positions": "", "states": [], "facts": [], "units": [],
                     "evidence": [], "patch": []}
        query = {"query": "семья Шики", "turns": ["s47.text.019"], "actors": ["karin"]}
        transport = Transport([tool_answer("read_memory", query), tool_answer("record_scene", arguments)])
        observed = []
        def lookup(value):
            observed.append(value)
            return {"sources": {"s47.text.019": {"gm": "Дословная история."}}}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("writer", "write", "Write", {}, memory_lookup=lookup)
        self.assertEqual(observed, [query])
        self.assertEqual(result["scene"], "Сцена.")
        self.assertEqual(transport.requests[0][1]["tool_choice"], "auto")
        self.assertIn("Дословная история.", transport.requests[1][1]["messages"][1]["content"])
        self.assertEqual(transport.requests[1][1]["tool_choice"], "auto")

    def test_follow_up_can_use_new_source_but_repeated_questions_do_not_loop(self):
        first, second = [tool_answer("read_memory", {"turns": [], "actors": [], "query": q})
                         for q in ("Нори", "его письмо")]
        transport = Transport([first, second, second, tool_answer("record_scene", {"scene": "Сцена."})])
        seen = []
        def lookup(item):
            seen.append(item["query"])
            return {"answer": "ссылка на " + item["query"]}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("writer", "write", "Write", {}, memory_lookup=lookup)
        self.assertEqual(seen, ["Нори", "его письмо"])
        self.assertEqual(result["scene"], "Сцена.")
        final = transport.requests[-1][1]
        self.assertEqual(final["tool_choice"]["function"]["name"], "record_scene")
        items = json.loads(final["messages"][1]["content"])["memory_results"]
        self.assertEqual([x["request"]["query"] for x in items], seen)

    def test_writer_can_consult_keeper_directly(self):
        question = {"target": "keeper", "query": "Что установлено?", "turns": [], "actors": []}
        transport = Transport([tool_answer("consult_peer", question),
                               tool_answer("record_scene", {"scene": "Сцена."})])
        seen = []
        def ask(value):
            seen.append(value)
            return {"status": "answered", "answer": "Сведения коллеги."}
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("writer", "write", "Write", {}, peer_lookup=ask)
        self.assertEqual(seen, [question])
        self.assertEqual(result["scene"], "Сцена.")
        self.assertIn("Сведения коллеги.", transport.requests[1][1]["messages"][1]["content"])

    def test_keeper_can_ask_writer_without_mandatory_review(self):
        transport = Transport([answer('{"facts":[],"peer_question":"Что означает реакция?"}'),
                               answer('{"facts":[]}')])
        seen = []
        def ask(value):
            seen.append(value)
            return {"status": "answered", "answer": "Это только предположение."}
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("keeper", "recall", "Recall", {"sources": {}}, peer_lookup=ask)
        self.assertEqual(seen[0]["target"], "writer")
        self.assertEqual(result, {"facts": []})
        self.assertIn("Это только предположение.", transport.requests[1][1]["messages"][1]["content"])

    def test_keeper_question_for_gpt_joins_preparation_without_an_extra_call(self):
        transport = Transport([answer('{"facts":[],"peer_question":"Когда разрешён исход?","peer_target":"gpt"}')])
        def unexpected(value):
            raise AssertionError("GPT is the real chat, not a remote subordinate")
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("keeper", "recall", "Recall", {"sources": {}}, peer_lookup=unexpected)
        self.assertEqual(result["question_for_gpt"], "Когда разрешён исход?")
        self.assertEqual(len(transport.requests), 1)

    def test_writer_advice_is_not_a_scene(self):
        transport = Transport([tool_answer("record_advice", {"answer": "Неясно.", "sources": [], "uncertainty": "Нет источника."})])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("writer", "advise", "Advise", {})
        self.assertEqual(result["answer"], "Неясно.")
        self.assertEqual(transport.requests[0][1]["tool_choice"]["function"]["name"], "record_advice")

    def test_scene_survives_missing_or_malformed_auxiliary_fields(self):
        incomplete = tool_answer("record_scene", {"scene": "Готовая сцена.",
                                 "patch": [{"field": "scene", "value_json": "не JSON"}]})
        transport = Transport([incomplete])
        with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("writer", "write", "Write", {})
        self.assertEqual(result["scene"], "Готовая сцена.")
        self.assertEqual(result["projection"]["delta"], {})
        self.assertEqual(len(transport.requests), 1)

    def test_scene_review_has_a_distinct_closed_schema(self):
        verdict = {"edits": [], "refresh_projection": False, "unresolved": []}
        transport = Transport([answer(json.dumps(verdict))])
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            result = agent_api.Models(opener=transport).call("keeper", "scene_review", "Review",
                           {"scene": "Готовая сцена.", "source_catalog": {"player": "Киваю."}})
        self.assertEqual(result, verdict)
        props = transport.requests[0][1]["tools"][0]["function"]["parameters"]["properties"]
        self.assertEqual(set(props), set(verdict))

    def test_finished_prose_goes_to_keeper_not_arbiter(self):
        projection = {"line": "Сцена", "situation": "У стола.", "states": {"nori": None},
                      "facts": [], "units": [], "evidence": [], "patch": []}
        transport = Transport([answer(json.dumps(projection))])
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key", "DEEPSEEK_API_KEY": "test-key"}, clear=True):
            client = agent_api.Models(opener=transport)
            result = client.call("keeper", "extract", "Extract", {"scene": "Готовая сцена.", "actors": ["nori"],
                                                               "turn_id": "s47.text.019"})
            with self.assertRaisesRegex(ValueError, "Unsupported remote role"):
                client.call("arbiter", "submit_review", "No", {"scene": "Готовая сцена."})
        self.assertEqual(result, projection)
        self.assertEqual(len(transport.requests), 1)
        url, request, _ = transport.requests[0]
        self.assertEqual(url, "https://openrouter.ai/api/v1/chat/completions")
        props = request["tools"][0]["function"]["parameters"]["properties"]
        self.assertEqual(set(props), set(projection))
        self.assertNotIn("status", props)
        self.assertNotIn("response_format", request)

    def test_ultra_native_tool_and_local_schema_validation(self):
        verdict = {"edits": [], "refresh_projection": False, "unresolved": [], "history_checks": []}
        transport = Transport([tool_answer("record_keeper_result", verdict),
                               tool_answer("record_keeper_result", {**verdict, "refresh_projection": "false"})])
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            client = agent_api.Models(opener=transport)
            data = {"scene": "Сцена.", "historical_spans": []}
            self.assertEqual(client.call("keeper", "scene_review", "Review", data), verdict)
            with self.assertRaises(agent_api.ProviderUnavailable):
                client.call("keeper", "scene_review", "Review", data)
        body = transport.requests[0][1]
        self.assertNotIn("response_format", body)
        self.assertEqual(body["tool_choice"]["function"]["name"], "record_keeper_result")
        self.assertEqual(body["reasoning"]["max_tokens"], 2048)
        self.assertEqual(len(transport.requests), 2)

    def test_keeper_invalid_output_cannot_trigger_a_paid_retry(self):
        transport = Transport([answer('{"facts":[]}', usage={"cost": 0.1})])
        client = agent_api.Models(opener=transport)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "test-key"}, clear=True):
            with self.assertRaises(agent_api.ProviderUnavailable):
                client.call("keeper", "recall", "JSON", {"sources": {}})
        self.assertEqual(len(transport.requests), 1)

import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import limits


class LimitsTest(unittest.TestCase):
    def test_warns_once_then_reminds_after_gap(self):
        root = Path(tempfile.mkdtemp())
        hot = {"cursor": {"id": "s09.text.050"}}
        got = limits.check(root, hot, hot_bytes=int(limits.HOT_LIMIT * 0.95), secret_bytes=0, engine=root)
        self.assertTrue(got["tell"])
        self.assertIn("HOT", got["items"][0]["what"])
        self.assertTrue(any("закрыть сессию" in a for a in got["items"][0]["acts"]))
        hot["cursor"]["id"] = "s09.text.055"
        self.assertFalse(limits.check(root, hot, hot_bytes=int(limits.HOT_LIMIT * 0.95), secret_bytes=0,
                                      engine=root)["tell"], "не повторять каждый ход")
        hot["cursor"]["id"] = "s09.text.066"
        self.assertTrue(limits.check(root, hot, hot_bytes=int(limits.HOT_LIMIT * 0.95), secret_bytes=0,
                                     engine=root)["tell"])

    def test_session_length_alone_never_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for seq in (10, 108, 120, 121, 500, 9999):
                with self.subTest(seq=seq):
                    hot = {"cursor": {"id": f"s09.text.{seq:03}"}}
                    self.assertIsNone(limits.check(root, hot, hot_bytes=1000,
                                                   secret_bytes=0, engine=root))

    def test_long_session_keeps_memory_and_chat_warnings_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hot = {"cursor": {"id": "s25.text.500"},
                   "fold": {"chat": {"turns": 10, "since": "s25.text.491"}}}
            self.assertIsNone(limits.check(root, hot, hot_bytes=1000,
                                           secret_bytes=0, engine=root))
            hot["fold"]["chat"] = {"turns": limits.CHAT_TURNS,
                                   "since": "s25.text.451"}
            got = limits.check(root, hot, hot_bytes=int(limits.HOT_LIMIT * 0.95),
                               secret_bytes=0, engine=root)
            self.assertEqual({i["key"] for i in got["items"]}, {"chat", "hot"})
            self.assertIn(limits.ACT_CHAT, next(i for i in got["items"]
                                               if i["key"] == "chat")["acts"])

    def test_old_session_warning_is_retired(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / limits.STATE
            state.parent.mkdir(parents=True)
            state.write_text(json.dumps({"said": {"session": 250120}}), encoding="utf-8")
            self.assertIsNone(limits.check(root, {"cursor": {"id": "s25.text.121"}},
                                           hot_bytes=1000, secret_bytes=0, engine=root))
            self.assertNotIn("session", json.loads(state.read_text(encoding="utf-8"))["said"])

    def test_rule_file_only_when_over_budget(self):
        # Близость правил к пределу держат тесты; игроку — только перерасход (23.11.2026).
        root = Path(tempfile.mkdtemp())
        (root / "campaigns/shiki").mkdir(parents=True)
        limit = limits.RULES["campaigns/shiki/SHIKI.md"]
        (root / "campaigns/shiki/SHIKI.md").write_text("ш" * (limit - 1), encoding="utf-8")
        self.assertIsNone(limits.check(root, {"cursor": {"id": "s09.text.010"}}, hot_bytes=0, secret_bytes=0,
                                       engine=root))
        (root / "campaigns/shiki/SHIKI.md").write_text("ш" * (limit + 1), encoding="utf-8")
        got = limits.check(root, {"cursor": {"id": "s09.text.010"}}, hot_bytes=0, secret_bytes=0, engine=root)
        self.assertIn("SHIKI.md", got["items"][0]["what"])

    def test_s23_private_peak_has_headroom_and_raise_is_offered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hot = {"cursor": {"id": "s23.text.200"},
                   "handoff": {"last_turn": "s23.text.200"}}
            self.assertIsNone(limits.check(root, hot, hot_bytes=118128,
                                           secret_bytes=1498779, engine=root))
            got = limits.check(root, hot, hot_bytes=118128,
                               secret_bytes=int(limits.GM_ONLY_NORM * 0.95),
                               engine=root)
            item = next(i for i in got["items"] if i["key"] == "gm_only")
            self.assertIn(limits.ACT_RAISE, item["acts"])
            self.assertFalse(item["over"])

    def test_trim_request_is_consumed(self):
        root = Path(tempfile.mkdtemp())
        (root / "recovery").mkdir()
        (root / limits.TRIM_REQUEST).write_text(json.dumps({"trim": True}), encoding="utf-8")
        self.assertTrue(limits.trim_requested(root))
        self.assertFalse(limits.trim_requested(root))

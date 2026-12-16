"""Offline transport/context checks for the isolated literary agent. No paid calls."""
import json
import tempfile
import unittest
from pathlib import Path
from rpg_engine import deepseek_writer as writer
from test_isolated_turn import fixture, OLD, NEW, PAST, PREV, HISTORY, GM, archive


class LiteraryAgent(unittest.TestCase):
    def packet(self, nxt):
        return {"schema": writer.SCHEMA, "id": NEW, "predecessor": OLD,
                "turn_sha": nxt["turn_file"], "player": "test action",
                "header": "date", "place": "Место", "decision": "resolved",
                "reference": "dialogue", "source_ids": [PAST],
                "visible": {"previous_scene": "old tail", "setting": "place",
                            "people": "people", "boundary": "stop"}}

    def test_both_skills_and_whole_visible_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nxt = fixture(root)
            previous = "s46.text.072"
            archive(root, previous, GM)
            (root / "archive/session-046-turns.jsonl").write_text(
                json.dumps({"id": previous, "gm": GM, "place": "Место"},
                           ensure_ascii=False) + "\n", encoding="utf-8")
            packet = self.packet(nxt)
            context = writer.author_input(root, packet)
            self.assertEqual(context["visible"]["previous_scene"], PREV)
            self.assertEqual(context["visible"]["episode"][previous], GM)
            self.assertEqual(context["visible"]["history"][PAST], HISTORY)
            self.assertIn("Автор интерактивного романа", context["literary_material"]["literary_skill"])
            self.assertIn("# Literary GM", context["literary_material"]["literary_gm_skill"])
            self.assertIn("Утверждённые пользователем образцы",
                          context["literary_material"]["literary_gm_scene_library"])
            raw = json.dumps(context, ensure_ascii=False)
            for hidden in ("PRIVATE_PLAYER", "PRIVATE_OOC", "TRUTH_ONLY", "NEXT_ONLY",
                           "PSYCHE_ONLY", "WILL_ONLY", "RULE_ONLY", "old tail"):
                self.assertNotIn(hidden, raw)

    def test_future_sources_and_stale_arbitration_stop_before_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = self.packet(fixture(root))
            packet["source_ids"] = [NEW]
            with self.assertRaises(ValueError):
                writer.author_input(root, packet)
            packet["source_ids"] = []
            packet["turn_sha"] = "0" * 40
            with self.assertRaises(ValueError):
                writer.author_input(root, packet)

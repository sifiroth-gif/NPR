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

    def test_examples_without_manuals_and_whole_visible_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nxt = fixture(root)
            previous = "s46.text.072"
            archive(root, previous, GM)
            (root / "archive/session-046-turns.jsonl").write_text(
                json.dumps({"id": previous, "gm": GM, "place": "Место"},
                           ensure_ascii=False) + "\n", encoding="utf-8")
            packet = self.packet(nxt)
            packet["visible"]["literary_gm"] = "RETIRED_MANUAL"
            context = writer.author_input(root, packet)
            self.assertNotIn("RETIRED_MANUAL", json.dumps(context, ensure_ascii=False))
            self.assertEqual(context["visible"]["previous_scene"], PREV)
            self.assertEqual(context["visible"]["episode"][previous], GM)
            self.assertEqual(context["visible"]["history"][PAST], HISTORY)
            self.assertIn("Мугами Шики", context["literary_material"]["shiki_character"])
            self.assertIn("Достоевский", context["literary_material"]["reader_taste"])
            self.assertIn("Я ведь на твою могилу ходила.", context["literary_material"]["emotional_example"])
            baseline = context["literary_material"]["approved_scene_baseline"]
            self.assertIn("Шики пошёл в резиденцию главы Кусы.", baseline)
            self.assertIn("нам с тобой вдвоём поговорить или мне кого-нибудь позвать?", baseline)
            self.assertNotIn("literary_gm_scene_library", context["literary_material"])
            material = context["literary_material"]
            self.assertIn("selected_classical_reference", material)
            self.assertIn("selected_player_reference", material)
            for redundant in ("classical_library", "literary_gm_craft", "psychology",
                              "dramaturgy", "npc_pressure", "literary_skill",
                              "literary_gm_skill", "literary_gm_profile"):
                self.assertNotIn(redundant, material)
            raw = json.dumps(context, ensure_ascii=False)
            for hidden in ("PRIVATE_PLAYER", "PRIVATE_OOC", "TRUTH_ONLY", "NEXT_ONLY",
                           "PSYCHE_ONLY", "WILL_ONLY", "RULE_ONLY", "old tail"):
                self.assertNotIn(hidden, raw)

    def test_voice_sources_and_explicit_fact_continuity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = self.packet(fixture(root))
            packet["voice_sources"] = {"Нори": [PAST]}
            packet["episode_facts"] = "Нори находится в комнате."
            context = writer.author_input(root, packet)["visible"]
            self.assertEqual(context["character_examples"]["Нори"][PAST], HISTORY)
            self.assertEqual(context["episode_facts"], packet["episode_facts"])
            self.assertNotIn("previous_scene", context)
            self.assertNotIn("episode", context)
            packet["voice_sources"] = {"Нори": [NEW]}
            with self.assertRaises(ValueError):
                writer.author_input(root, packet)

    def test_revision_reads_earlier_episode_not_rejected_prose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nxt = fixture(root)
            previous = "s46.text.072"
            archive(root, previous, GM)
            (root / "archive/session-046-turns.jsonl").write_text(
                json.dumps({"id": previous, "gm": GM, "place": "Место"},
                           ensure_ascii=False) + "\n", encoding="utf-8")
            turn = json.loads((root / "recovery/TURN.json").read_text())
            turn["review"] = {"predecessor": previous}
            (root / "recovery/TURN.json").write_text(json.dumps(turn), encoding="utf-8")
            packet = self.packet(nxt)
            packet.update(id=OLD, revision=True, episode_start=previous,
                          turn_sha=writer.blob(root, "recovery/TURN.json"))
            context = writer.author_input(root, packet)
            self.assertEqual(context["visible"]["previous_scene"], GM)
            self.assertNotIn(PREV, json.dumps(context, ensure_ascii=False))
            self.assertIn("task", context)
            packet["source_ids"] = [OLD]
            with self.assertRaises(ValueError):
                writer.author_input(root, packet)

    def test_previous_scene_is_optional_and_restored_from_accepted_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = self.packet(fixture(root))
            del packet["visible"]["previous_scene"]
            writer.validate(packet)
            context = writer.author_input(root, packet)
            self.assertEqual(context["visible"]["previous_scene"], PREV)
            self.assertEqual(context["visible"]["history"][PAST], HISTORY)
            for key in ("setting", "people", "boundary"):
                incomplete = dict(packet, visible=dict(packet["visible"]))
                del incomplete["visible"][key]
                with self.assertRaisesRegex(ValueError, "visible required"):
                    writer.validate(incomplete)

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

    def test_complete_episode_crosses_places_and_old_byte_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nxt = fixture(root)
            first, previous = "s46.text.071", "s46.text.072"
            large = GM.replace("Шики кивнул.", "А" * 55000)
            archive(root, first, large)
            archive(root, previous, GM)
            rows = [{"id": first, "gm": large, "place": "Earlier place"},
                    {"id": previous, "gm": GM, "place": "Another place"}]
            (root / "archive/session-046-turns.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                encoding="utf-8")
            packet = self.packet(nxt)
            packet["episode_start"] = first
            context = writer.author_input(root, packet)
            self.assertEqual(list(context["visible"]["episode"]), [first, previous])
            self.assertEqual(context["visible"]["episode"][first], large)
            self.assertGreater(len(large.encode()), 96000)
            packet["episode_start"] = previous
            self.assertEqual(list(writer.author_input(root, packet)["visible"]["episode"]),
                             [previous])

    def test_footer_is_formatting_not_a_second_paid_generation(self):
        scene = "**Суббота, 16 сентября 1305 года · 16:00**\n\n*Кабинет.*\n\nШики слушал."
        expected = scene + "\n\n**Ход Шики.**"
        for text in (scene, expected, scene + "\n\nХод Шики.",
                     scene + "\n\n***Ход Шики.***"):
            self.assertEqual(writer.final_prose(
                {"finish_reason": "stop", "message": {"content": text}}), expected)
        for reason in ("length", "content_filter", None):
            with self.assertRaises(ValueError):
                writer.final_prose({"finish_reason": reason, "message": {"content": scene}})
        for text in ("", "Ход Шики.", "Undated prose"):
            with self.assertRaises(ValueError):
                writer.final_prose({"finish_reason": "stop", "message": {"content": text}})

    def test_optional_author_facts_are_separated_from_prose(self):
        scene = "**16 сентября 1305 года · 16:00**\n\n*Кабинет.*\n\nШики слушал."
        footer = "\n\n**Ход Шики.**"
        note = "- + Итачи вошёл.\n- ~ Итачи обеспокоен.\n- ? Вопрос открыт.\n- - Разговор закончился."
        for prose in (scene, "[СЦЕНА]:\n" + scene, scene + footer):
            choice = {"finish_reason": "stop",
                      "message": {"content": prose + "\n\n[ФАКТЫ]:\n" + note}}
            self.assertEqual(writer.final_output(choice), (scene + footer, note))
            self.assertNotIn("[ФАКТЫ]", writer.final_prose(choice))
        self.assertEqual(writer.final_output({"finish_reason": "stop",
                         "message": {"content": scene}}), (scene + footer, ""))
        self.assertEqual(writer.final_output({"finish_reason": "stop",
                         "message": {"content": scene + "\n[ФАКТЫ]:\n"}}),
                         (scene + footer, ""))
        with self.assertRaises(ValueError):
            writer.final_output({"finish_reason": "stop",
                                 "message": {"content": "[ФАКТЫ]:\n" + note}})


    def test_sparse_scope_preserves_full_episode_and_source_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = self.packet(fixture(root))
            packet["episode_start"] = "s44.text.001"
            packet["voice_sources"] = {"Нори": ["s22.text.003"]}
            paths = writer.checkout_paths(root, packet)
            for i in (44, 45, 46):
                self.assertIn(f"/archive/session-{i:03d}-turns.jsonl", paths)
                self.assertIn(f"/archive/turns/s{i:02d}/", paths)
            self.assertIn("/archive/session-022-turns.jsonl", paths)
            self.assertIn("/archive/turns/s22/s22.text.003.md", paths)
            self.assertIn("/archive/turns/s" + PAST.split(".")[0][1:] + "/" + PAST + ".md", paths)
            self.assertIn("/recovery/TURN.json", paths)
            self.assertNotIn("/archive/meaning/", paths)
            packet["source_ids"] = [NEW]
            with self.assertRaises(ValueError):
                writer.checkout_paths(root, packet)

    def test_fact_marker_without_colon_is_not_prose(self):
        scene = "**16 сентября 1305 года · 16:00**\n\nШики слушал.\n\n**Ход Шики.**"
        text = scene + "\n\n[ФАКТЫ]\n+ Новая деталь.\n\n**Ход Шики.**"
        gm, facts = writer.final_output({"finish_reason": "stop",
                                         "message": {"content": text}})
        self.assertEqual(gm, scene)
        self.assertTrue(facts.startswith("+ Новая деталь."))

    def test_failure_diagnostic_discloses_check_not_raw_data(self):
        try:
            writer.require(False, "stale arbitration")
        except ValueError as exc:
            self.assertIn("stale arbitration", writer.failure_diagnostic(exc))
        try:
            raise ValueError("private response body or secret")
        except ValueError as exc:
            message = writer.failure_diagnostic(exc)
            self.assertIn("ValueError", message)
            self.assertNotIn("private response body or secret", message)
        try:
            raise ValueError("No published scene for s47.text.006")
        except ValueError as exc:
            self.assertIn("No published scene for s47.text.006",
                          writer.failure_diagnostic(exc))

    def test_adaptive_generation_parameters_without_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = self.packet(fixture(Path(tmp)))
            context = {"prose": "large context " * 60000}
            for mode, budget, thinking in (("standard", 8192, "disabled"),
                                           ("extended", 16384, "disabled"),
                                           ("reflective", 65536, "enabled")):
                packet["writing_mode"] = mode
                payload = writer.model_payload(packet, context)
                self.assertEqual(payload["max_tokens"], budget)
                self.assertEqual(payload["thinking"]["type"], thinking)
                self.assertEqual(json.loads(payload["messages"][1]["content"]), context)
                self.assertNotIn("writing_mode", payload["messages"][1]["content"])
            packet["max_output_tokens"] = 100000
            self.assertEqual(writer.model_payload(packet, context)["max_tokens"], 100000)
            packet["max_output_tokens"] = writer.MODEL_MAX_OUTPUT_TOKENS + 1
            with self.assertRaises(ValueError):
                writer.model_payload(packet, context)

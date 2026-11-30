"""Regression: an abandoned item/status must not be resurrected by old canon."""
import json
from pathlib import Path
import tempfile
import unittest

from rpg_engine import entity_memory, memory_guard, wiki


def event(ident="s20.text.044"):
    return {"id": ident, "at": "0010-05-23T18:23:00", "d": {
        "entity_facts": {"actor": {"label": "Итачи", "aliases+": ["Итачи Учиха"],
            "facts+": [{"id": "cloak.left", "field": "cloak_possession", "value": False,
                        "source": ident, "visibility": "player_known",
                        "valid_from": "0010-05-23T18:23:00",
                        "narration_guard": {
                            "terms": ["плащ акацуки"],
                            "forbidden": ["рядом лежал его старый плащ акацуки"]}},
                       {"id": "membership.left", "field": "affiliation", "value": "left",
                        "source": ident, "visibility": "player_known"},
                       {"id": "secret", "field": "secret", "value": "private",
                        "source": ident, "visibility": "gm_only"}]}}}}


class StateContinuityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root / "archive"
        self.archive.mkdir()
        (self.archive / "deltas").mkdir()
        self.row = event()
        self.deltas = self.archive / "deltas/session-020.jsonl"
        self.deltas.write_text(json.dumps(self.row, ensure_ascii=False) + "\n", encoding="utf-8")
        # Actual compact journal has no d. Do not lose accepted deltas.
        (self.archive / "session-020-turns.jsonl").write_text(json.dumps({
            "id": self.row["id"], "at": self.row["at"], "gm": "Плащ и кольцо оставлены."
        }, ensure_ascii=False) + "\n", encoding="utf-8")

    def test_real_archive_rebuild_and_public_negative_facts(self):
        data = entity_memory.rebuild(self.root)
        for _ in range(3):
            self.assertEqual(entity_memory.rebuild(self.root), data)
        view = entity_memory.current_view(data, ["actor"], "0010-06-09T08:00:00")
        facts = {f["field"]: f for f in view["actor"]["facts"]}
        self.assertIs(facts["cloak_possession"]["value"], False)
        self.assertEqual(facts["cloak_possession"]["source"], "s20.text.044")
        self.assertEqual(facts["cloak_possession"]["visibility"], "player_known")
        self.assertNotIn("secret", facts)
        # Reprojection of a compact view must retain visibility.
        self.assertEqual(entity_memory.current_view({"entities": view}, ["actor"],
                         "0010-06-09T08:00:00"), view)

    def test_accepted_amend_overrides_legacy_delta(self):
        legacy = self.archive / "session-020-turns.jsonl"
        legacy.write_text(json.dumps(self.row) + "\n", encoding="utf-8")
        corrected = {"id": self.row["id"], "at": self.row["at"], "d": {}}
        self.deltas.write_text(json.dumps(corrected) + "\n", encoding="utf-8")
        self.assertNotIn("actor", entity_memory.rebuild(self.root)["entities"])

    def test_literal_resurrection_is_rejected_but_testimony_is_not_fact(self):
        data = entity_memory.rebuild(self.root)
        turn = {"id": "s21.text.084", "at": "0010-06-09T08:00:00",
                "gm": "Итачи читал книгу. Рядом лежал его старый плащ Акацуки.",
                "d": {"scene": {"present": ["actor"]}}}
        self.assertTrue(memory_guard.review(data, turn)["errors"])
        self.assertTrue(memory_guard.guarded_fact_cues(data, turn))
        turn["gm"] = "**Итачи:** — Рядом лежал его старый плащ Акацуки."
        self.assertFalse(memory_guard.review(data, turn)["errors"])
        # A genuinely new, explicitly superseding event permits reacquisition.
        turn["gm"] = "Итачи читал книгу. Рядом лежал его старый плащ Акацуки."
        turn["d"]["entity_facts"] = {"actor": {"facts+": [
            {"field": "cloak_possession", "value": True, "source": turn["id"],
             "visibility": "player_known", "supersedes": ["cloak.left"]}]}}
        self.assertFalse(memory_guard.review(data, turn)["errors"])
        del turn["d"]["entity_facts"]["actor"]["facts+"][0]["supersedes"]
        self.assertTrue(memory_guard.review(data, turn)["errors"])

    def test_wiki_keeps_false_zero_and_excludes_explicit_secrets(self):
        data = entity_memory.rebuild(self.root)
        data["entities"]["actor"]["facts"].append(
            {"id": "zero", "field": "balance", "value": 0, "source": "s20.text.044",
             "visibility": "player_known"})
        store = {}
        wiki._merge_ledger(store, data, "0010-06-09T08:00:00")
        stable = store["actor"]["stable"]
        self.assertEqual(stable["cloak_possession"][-1]["v"], "нет")
        self.assertEqual(stable["balance"][-1]["v"], "0")
        self.assertNotIn("secret", stable)
        self.assertTrue(all(stable.values()))

    def test_omitted_object_transition_produces_a_review_cue(self):
        turn = {"gm": "Итачи забрал лекарства. Плащ и кольцо он оставил на столе.",
                "d": {"scene": {"present": ["actor"]}}}
        self.assertTrue(memory_guard.transition_cues(turn))
        turn["d"]["things"] = {"cloak": {"now": {"holder": None}}}
        self.assertFalse(memory_guard.transition_cues(turn))

    def test_temporal_fact_not_active_after_its_end(self):
        data = entity_memory.rebuild(self.root)
        data["entities"]["actor"]["facts"][0]["valid_until"] = "0010-06-01T00:00:00"
        view = entity_memory.current_view(data, ["actor"], "0010-06-09T08:00:00")
        self.assertNotIn("cloak_possession", [f["field"] for f in view["actor"]["facts"]])


if __name__ == "__main__":
    unittest.main()

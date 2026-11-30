"""Private memory headroom without changing the played campaign."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpg_engine import aging, hot as engine, limits, obligations


class PrivateMemoryTest(unittest.TestCase):
    def test_lossless_compact_private_state_roundtrip(self):
        original = {
            "schema": engine.SCHEMA,
            "cursor": {"id": "s22.text.047"},
            "_psyche": {"npc": {"intent": {"a": {"goal": "Живой план"}}}},
            "_will": {"happened": [{"id": "evt_test", "outcome": "Событие", "news": "deferred"}]},
            "_undo": {"history": ["Снимок"]},
            "offscreen": {"truth": {"secret": "Тайна"}, "clocks": {}, "resolved": []},
        }
        with tempfile.TemporaryDirectory() as tmp:
            expected_public, expected_private = engine._split_state(original)
            expected_private.pop("undo")
            texts, changed = engine._write_state(tmp, original)
            self.assertTrue(changed)
            self.assertEqual(json.loads(texts[0]), expected_public)
            self.assertEqual(json.loads(texts[1]), expected_private)
            self.assertLess(len(texts[1].encode("utf-8")),
                            len(engine._dump(expected_private).encode("utf-8")))
            recovered, before = engine._read_state(tmp)
            for key in ("_psyche", "_will", "_undo", "offscreen"):
                self.assertEqual(recovered[key], original[key])
            _, changed_again = engine._write_state(tmp, recovered, before)
            # Other default public fields can be materialized on read; the
            # private record itself must stay byte-stable.
            self.assertEqual((Path(tmp) / engine.SECRET_PATH).read_text(encoding="utf-8"), texts[1])

    def test_private_pressure_is_independent_and_undo_is_excluded(self):
        state = {"schema": engine.SCHEMA, "cursor": {"id": "s22.text.047"},
                 "_undo": {"blob": "ж" * 10000}}
        with patch.object(engine, "HOT_NORM", 100000), patch.object(limits, "GM_ONLY_NORM", 1000):
            self.assertFalse(engine._needs_tight_memory(state))
            state["_psyche"] = {"npc": {"memories": ["ж" * 1000]}}
            self.assertTrue(engine._needs_tight_memory(state))
        with tempfile.TemporaryDirectory() as tmp:
            state = {"cursor": {"id": "s22.text.047"}}
            report = aging.apply(tmp, state, needs_tight=lambda _: True, compact_inactive=True)
            self.assertEqual(report["tight"], 1)

    def test_old_inactive_cue_archives_losslessly_and_reactivates(self):
        def row(kind, inactive="s20.text.005"):
            return {"kind": kind, "text": "old text", "since": "s20.text.001",
                    "last": "s20.text.002", "inactive": inactive, "offered": 2,
                    "offered_at": "s20.text.003"}
        old = obligations.key("scene", "old text")
        entries = {old: row("scene"), "recent": row("scene", "s22.text.002"),
                   "news": row("news"), "due": row("due"), "arc": row("arc"),
                   "resync": row("resync"), "active": row("scene")}
        entries["active"].pop("inactive")
        initial = copy.deepcopy(entries)
        state = {"cursor": {"id": "s22.text.047"}, "_will": {"obligations": entries}}
        with tempfile.TemporaryDirectory() as tmp:
            report = aging._pass(tmp, state, aging.TIGHT, compact_inactive=True)
            self.assertEqual(report["obligations_inactive"], 1)
            self.assertNotIn("text", entries[old])
            self.assertNotIn("done", entries[old])
            self.assertEqual(entries[old]["offered"], 2)
            for ident in ("recent", "news", "due", "arc", "resync", "active"):
                self.assertEqual(entries[ident], initial[ident])
            archive = aging.load(tmp, "obligations-inactive.GM_ONLY.jsonl")
            self.assertEqual(len(archive), 1)
            record = next(iter(archive.values()))
            self.assertEqual(record["id"], old)
            self.assertEqual(record["value"], initial[old])
            self.assertNotIn("obligations_inactive", aging._pass(tmp, state, aging.TIGHT, compact_inactive=True))
            # The same cue is recalculated by its source when relevant again.
            texts, ids, _ = obligations.select(state, [("scene", "updated cue", old)])
            self.assertEqual(ids, [old])
            self.assertEqual(texts, ["updated cue"])
            self.assertEqual(entries[old]["offered"], 3)
            self.assertNotIn("inactive", entries[old])


if __name__ == "__main__":
    unittest.main()

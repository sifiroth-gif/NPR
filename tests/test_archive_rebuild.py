import json
from pathlib import Path
import tempfile
import unittest

from rpg_engine import archive_rebuild as rebuild


class ArchiveRebuildTests(unittest.TestCase):
    def setUp(self):
        self.row = {"id": "s48.text.025", "at": "0028-09-17T11:04:00", "place": "Двор",
                    "kind": "play", "player": "Я уйду.", "gm": "Исида кивнул. Шики вышел."}
        self.claim = {"turn": self.row["id"], "field": "gm", "quote": "Шики вышел.",
                      "subject": "shiki", "predicate": "покинул", "object": "помещение",
                      "related": [], "holder": "", "event_at": "", "modality": "event"}
        self.reading = {"receipts": [{"turn": self.row["id"], "field": "gm",
                                     "quote": "Исида кивнул."}], "claims": [self.claim]}

    def test_receipt_must_cover_every_source(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            rebuild.validate_read({"receipts": [], "claims": []}, [self.row])
        claims, discarded = rebuild.validate_read(self.reading, [self.row])
        self.assertEqual((claims, discarded), ([self.claim], 0))

    def test_player_intention_is_not_played_action(self):
        reading = {**self.reading, "claims": [{**self.claim, "field": "player", "quote": "Я уйду."}]}
        self.assertEqual(rebuild.validate_read(reading, [self.row]), ([], 1))

    def test_independent_audit_required_for_every_claim(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            rebuild.apply_audit([self.claim], {"decisions": []})
        self.assertEqual(rebuild.apply_audit([self.claim], {"decisions": [
            {"index": 0, "keep": False, "reason": "Не следует из источника"}]}), [])

    def test_free_only_reading_survives_failed_audit(self):
        from rpg_engine.agent_api import ProviderUnavailable
        case = self
        class Models:
            def __init__(self, fail):
                self.fail, self.stages = fail, []
            def call(self, role, stage, prompt, data, **kwargs):
                case.assertEqual(role, "keeper")
                self.stages.append(stage)
                if stage == "archive_study":
                    return case.reading
                if self.fail:
                    raise ProviderUnavailable("keeper", "http 429")
                return {"decisions": [{"index": 0, "keep": True, "reason": "Источник"}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "reading.json"
            first = Models(True)
            with self.assertRaises(ProviderUnavailable):
                rebuild.read_batch([self.row], {}, [], first, reading_path=path)
            self.assertTrue(path.is_file())
            second = Models(False)
            part = rebuild.read_batch([self.row], {}, [], second, reading_path=path)
            self.assertEqual(second.stages, ["archive_audit"])
            self.assertEqual(part["claims"], [self.claim])

    def test_full_graph_with_source_links_and_partial_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            rows = {self.row["id"]: self.row}
            part = {"turns": list(rows), "claims": [self.claim], "discarded": 0}
            names = {"shiki": {"display": "Шики", "forms": ["шики"], "parts": {"шики"}}}
            meta = rebuild.render(state, rows, [part], names, "a"*40, False)
            self.assertFalse(meta["complete"])
            meta = rebuild.render(state, rows, [part], names, "a"*40, True)
            self.assertTrue(meta["complete"])
            self.assertEqual(meta["reviewed_turns"], 1)
            dest = state / rebuild.DIR
            self.assertIn(self.row["id"], (dest/"wiki/shiki.md").read_text())
            self.assertTrue((dest/"graph.sqlite").is_file())
            claim = json.loads((dest/"claims.jsonl").read_text())
            self.assertEqual(claim["source_sha256"], rebuild.source_digest(self.row))

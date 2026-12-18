import unittest
from rpg_engine.scene_review import apply


class SceneReviewTests(unittest.TestCase):
    def setUp(self):
        self.gm = "**Сегодня · 11:04**\n\nЛежало непрочитанное второй день письмо. Он улыбнулся.\n\n**Ход Шики.**"
        self.catalog = {"s48.text.014": "Сегодня в 10:42 Шики дочитал письмо до конца."}
        self.edit = {"old": "непрочитанное второй день письмо", "new": "прочитанное утром письмо",
                     "source": "s48.text.014", "evidence": "Шики дочитал письмо до конца.",
                     "reason": "Хронология письма"}

    def verdict(self, edits=(), unresolved=(), refresh=False):
        return {"edits": list(edits), "unresolved": list(unresolved), "refresh_projection": refresh}

    def test_no_edits_means_exact_prose(self):
        self.assertEqual(apply(self.gm, self.verdict(), self.catalog), (self.gm, False))

    def test_minimal_patch_and_memory_refresh(self):
        self.assertEqual(apply(self.gm, self.verdict([self.edit]), self.catalog),
                         (self.gm.replace(self.edit["old"], self.edit["new"]), True))

    def test_only_memory_needs_refresh(self):
        self.assertEqual(apply(self.gm, self.verdict(refresh=True), self.catalog), (self.gm, True))

    def test_reject_invented_evidence_and_unanchored_or_overlapping_replacement(self):
        for edit in ({**self.edit, "source": "s01.text.001"}, {**self.edit, "evidence": "не было"},
                     {**self.edit, "old": "вымышленный текст"}, {**self.edit, "old": self.gm}):
            with self.assertRaises(ValueError):
                apply(self.gm, self.verdict([edit]), self.catalog)
        with self.assertRaises(ValueError):
            apply(self.gm, self.verdict([self.edit, self.edit]), self.catalog)

    def test_unresolved_contradiction_is_not_published(self):
        finding = {k: v for k, v in self.edit.items() if k != "new"}
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            apply(self.gm, self.verdict(unresolved=[finding]), self.catalog)

    def test_explicit_historical_spans_require_coverage_and_exact_evidence(self):
        from rpg_engine.scene_review import historical_spans
        spans = historical_spans(self.gm)
        self.assertEqual(len(spans), 1)
        verdict = self.verdict([self.edit])
        verdict["history_checks"] = []
        with self.assertRaisesRegex(ValueError, "Incomplete historical"):
            apply(self.gm, verdict, self.catalog, spans)
        verdict["history_checks"] = [{"index": spans[0]["index"], "status": "needs_edit",
                                      "source": "s48.text.014", "evidence": self.edit["evidence"],
                                      "reason": "Письмо прочитано сегодня."}]
        self.assertTrue(apply(self.gm, verdict, self.catalog, spans)[1])
        verdict["edits"] = []
        with self.assertRaisesRegex(ValueError, "not repaired"):
            apply(self.gm, verdict, self.catalog, spans)

    def test_reviewer_repair_uses_same_scene_and_exact_validation_error(self):
        from unittest.mock import Mock
        from rpg_engine.scene_review import checked_review, historical_spans
        spans = historical_spans(self.gm)
        good = self.verdict([self.edit])
        good["history_checks"] = [{"index": spans[0]["index"], "status": "needs_edit",
                                   "source": "s48.text.014", "evidence": self.edit["evidence"],
                                   "reason": "Хронология."}]
        bad = {**good, "history_checks": []}
        models, report = Mock(), Mock()
        models.call.side_effect = [bad, good]
        data = {"scene": self.gm, "source_catalog": self.catalog, "historical_spans": spans}
        reviewed, refresh, verdict = checked_review(models, "prompt", data, report)
        self.assertEqual(reviewed, self.gm.replace(self.edit["old"], self.edit["new"]))
        self.assertTrue(refresh)
        self.assertEqual(verdict, good)
        retry = models.call.call_args.args[3]
        self.assertEqual(retry["scene"], self.gm)
        self.assertEqual(retry["source_catalog"], {"s48.text.014": "[E1] " + self.catalog["s48.text.014"]})
        self.assertEqual(retry["review_repair"]["reason"], "Incomplete historical review")
        self.assertEqual(report.call_args.args[0]["reason"], "Incomplete historical review")

    def test_reviewer_repair_never_bypasses_failed_review(self):
        from unittest.mock import Mock
        from rpg_engine.scene_review import checked_review, historical_spans
        models = Mock()
        models.call.return_value = {**self.verdict(), "history_checks": []}
        data = {"scene": self.gm, "source_catalog": self.catalog,
                "historical_spans": historical_spans(self.gm)}
        with self.assertRaisesRegex(ValueError, "Incomplete historical"):
            checked_review(models, "prompt", data)
        self.assertEqual(models.call.call_count, 2)

    def test_addressed_evidence_and_scene_fragment_resolve_to_original_bytes(self):
        from unittest.mock import Mock
        from rpg_engine.scene_review import checked_review, historical_spans, review_index
        spans = historical_spans(self.gm)
        data = {"scene": self.gm, "source_catalog": self.catalog, "historical_spans": spans}
        indexed, _, fragments = review_index(data)
        self.assertIn("[E1]", indexed["source_catalog"]["s48.text.014"])
        old = spans[0]["text"]
        ident = next(k for k, v in fragments.items() if v == old)
        edit = {**self.edit, "old": ident, "new": "Лежало прочитанное утром письмо.",
                "source": "", "evidence": "E1"}
        verdict = self.verdict([edit])
        verdict["history_checks"] = [{"index": spans[0]["index"], "status": "needs_edit",
                                      "source": "", "evidence": "E1", "reason": "Хронология."}]
        models = Mock()
        models.call.return_value = verdict
        reviewed, refresh, resolved = checked_review(models, "prompt", data)
        self.assertEqual(reviewed, self.gm.replace(old, edit["new"]))
        self.assertTrue(refresh)
        self.assertEqual(resolved["edits"][0]["source"], "s48.text.014")
        self.assertEqual(resolved["edits"][0]["evidence"], self.catalog["s48.text.014"])
        self.assertEqual(resolved["edits"][0]["old"], old)
        self.assertEqual(models.call.call_count, 1)

    def test_unknown_evidence_address_never_admits_scene(self):
        from unittest.mock import Mock
        from rpg_engine.scene_review import checked_review, historical_spans
        spans = historical_spans(self.gm)
        verdict = self.verdict([self.edit])
        verdict["history_checks"] = [{"index": spans[0]["index"], "status": "needs_edit",
                                      "source": "s48.text.014", "evidence": "E99999",
                                      "reason": "Хронология."}]
        models = Mock()
        models.call.return_value = verdict
        with self.assertRaisesRegex(ValueError, "Unanchored historical claim"):
            checked_review(models, "prompt", {"scene": self.gm, "source_catalog": self.catalog,
                                              "historical_spans": spans})

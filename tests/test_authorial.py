"""Regression: adaptive prose must not resurrect the old compulsory horror."""
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import authorial, directives, dread, favor, preflight


class AuthorialTest(unittest.TestCase):
    def test_interactive_novel_starts_after_player_approval(self):
        self.assertEqual(authorial.RULE, authorial.rule_for("s41.text.045"))
        self.assertEqual(authorial.NOVEL_RULE, authorial.rule_for("s41.text.046"))
        self.assertIn("сцена первична", authorial.rule_for("s42.text.001"))

    def test_revision_boundary_and_historical_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / directives.SEED
            path.parent.mkdir(parents=True)
            data = {"standing": [{"id": ident, "text": "old "+ident}
                                 for ident in authorial.REVISIONS] +
                                [{"text": "Unrelated"}]}
            path.write_text(json.dumps(data), encoding="utf-8")
            old = directives.active(root, {"cursor": {"id": "s38.text.057"}})
            new = directives.active(root, {"cursor": {"id": "s38.text.058"}})
            self.assertEqual(len(old), len(data["standing"]))
            self.assertFalse(set(authorial.REVISIONS) & {r["id"] for r in new})
            self.assertIn("Unrelated", [r["text"] for r in new])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), data)
            self.assertTrue(any("Адаптивная авторская личность" in r["text"] for r in new))

    def test_stale_packet_projection_retires_old_style(self):
        ident = "dir_0623f42c5c33792e"
        view = {"standing_ids": [ident], "standing": ["old word quota"]}
        turn = {"id": "s38.text.059", "player": "Дальше"}
        self.assertEqual(directives.project_view(view, turn)["standing_ids"], [])

    def test_literary_reminder_and_retired_screenplay_directive(self):
        old_id = "dir_c16336cc41cdbdb6"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / directives.SEED
            path.parent.mkdir(parents=True)
            data = {"standing": [{"id": old_id, "text": "old screenplay label"},
                                 {"text": "Unrelated"}]}
            path.write_text(json.dumps(data), encoding="utf-8")
            old = directives.active(root, {"cursor": {"id": "s43.text.092"}})
            live = directives.active(root, {"cursor": {"id": "s43.text.093"}})
            self.assertIn(old_id, {r["id"] for r in old})
            self.assertNotIn(old_id, {r["id"] for r in live})
            self.assertIn("Unrelated", [r["text"] for r in live])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), data)
        view = {"standing_ids": [old_id], "standing": ["old screenplay label"]}
        projected = directives.project_view(view, {"id": "s43.text.094", "player": "Дальше"})
        self.assertEqual(projected["standing_ids"], [])
        self.assertEqual(authorial.NOVEL_RULE, authorial.rule_for("s43.text.093"))
        self.assertIn(authorial.LITERARY_REMINDER, authorial.rule_for("s43.text.094"))
        self.assertIn(authorial.LITERARY_REMINDER, authorial.rule_for("s44.text.001"))

    def test_ordinary_phone_does_not_select_horror_by_prop(self):
        pack = {"scene_context": {"positions": "Шики говорит по связи, коммуникатор у уха"}}
        classic, sample = authorial.reference_material(pack, focus="dialogue")
        self.assertIn("L3", classic)
        self.assertIn("Референс 1 — 7/10", sample)
        self.assertIn("Референс 2 — 8/10", sample)
        self.assertNotIn("больница Батлера", sample)
        classic, sample = authorial.reference_material(pack, focus="uncanny")
        self.assertIn("L5", classic)
        self.assertIn("Голос из палаты девятнадцать", sample)
        classic, sample = authorial.reference_material(pack, combat=True, focus="dialogue")
        self.assertIn("L2", classic)

    def test_calm_scene_needs_no_dread(self):
        h = {"cursor": {"id": "s38.text.058"}, "cast": {"friend": {}},
             "scene": {"present": ["shiki", "friend"]},
             "_horror": {"quiet": 5, "due": {"since": "s38.text.055"},
                         "react": {"friend": {"quiet": 5, "need": True}}}}
        self.assertEqual(dread.pending(h, ["shiki", "friend"]), [])
        self.assertIsNone(favor.unease_must(h))
        dread.after_turn(h, {"id": "s38.text.059", "gm": "Друзья допили чай."}, {}, {})
        self.assertNotIn("due", h["_horror"])
        self.assertNotIn("react", h["_horror"])
        self.assertFalse(h.get("_checks"))
        self.assertIsNone(dread.brief(h, ["friend"])["due"])

    def test_no_word_or_gesture_quota_after_transition(self):
        turn = {"id": "s38.text.059", "gm": "**Друг:** — Спасибо.",
                "d": {"scene": {"present": ["shiki", "friend"]}}}
        self.assertNotIn("≥180", preflight.ADAPTIVE_RULE)
        self.assertIn("Нет квот", preflight.ADAPTIVE_RULE)

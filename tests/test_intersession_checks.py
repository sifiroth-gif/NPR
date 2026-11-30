"""Regression tests for the audited S21 handoff; no game turn is created."""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from rpg_engine import canon, continuity_guard, hot, keeper


class IntersessionChecksTest(unittest.TestCase):
    def test_exact_birthday_points_to_next_year(self):
        born = {"born": "1261-06-09"}
        for date, expected, next_date in [
            (dt.date(1287, 6, 8), 25, "09.06.1287"),
            (dt.date(1287, 6, 9), 26, "09.06.1288"),
            (dt.date(1287, 6, 10), 26, "09.06.1288"),
        ]:
            age, note = canon.age_of(born, date)
            self.assertEqual(age, expected)
            self.assertIn(f"{expected + 1} — с {next_date}", note)

    def test_pacing_directive_is_not_character_speech(self):
        self.assertEqual(continuity_guard.player_speech(
            "И снова дальше по игре не забывай 7 забрать комплект, упаковать его и спрятать в убежище, это подарок Итачи на день рождения 9 июня не проматываем"), "")
        self.assertEqual(continuity_guard.player_speech("В логике всех событий двинь игру как художественный текст к моменту начала арки Йига "), "")
        self.assertTrue(continuity_guard.player_speech("Не забывай, что я обещал вернуться за тобой."))
        self.assertTrue(continuity_guard.player_speech("#открываю дверь# Не забывай нашу договорённость."))

    def test_acknowledgement_is_exact_and_cursor_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "memory/_curated/check_resolutions.json"
            path.parent.mkdir(parents=True)
            row = {"kind": "review", "text": "old", "source": "s21.text.084", "reason": "verified"}
            prior = dict(row, turn="s21.text.083", text="prior")
            path.write_text(json.dumps({"closed_session": 21, "cursor": "s21.text.084",
                                       "checks": [row, prior]}), encoding="utf-8")
            old = {"turn": "s21.text.084", "kind": "review", "text": "old"}
            other = dict(old, text="unreviewed")
            later = dict(old, turn="s22.text.001")
            state = {"cursor": {"id": "s21.text.084"},
                     "handoff": {"closed": 21, "last_turn": "s21.text.084"},
                     "_checks": [old, other, later, dict(old, turn="s21.text.083", text="prior")]}
            hot._acknowledge_closed_checks(root, state)
            self.assertEqual(state["_checks"], [other, later])
            state["cursor"]["id"] = "s22.text.001"
            state["_checks"] = [old, other, later]
            hot._acknowledge_closed_checks(root, state)
            self.assertEqual(state["_checks"], [old, other, later])

    def test_recover_rejected_item_once_from_exact_delta(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "archive/deltas/session-022.jsonl"
            path.parent.mkdir(parents=True)
            row = {"id": "s22.text.152", "d": {"things": {"paper": {
                "new": {"name": "document", "holder": "karin", "place": "table"},
                "why": "shown"}}}}
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            state = {"cursor": {"id": "s22.text.153", "at": "0010-10-03T07:46:00"}}
            spec = [{"cursor": "s22.text.153", "source": "s22.text.152", "key": "paper"}]
            keeper.restore_rejected_things(root, state, spec)
            self.assertEqual(state["things"]["paper"]["where"], "table")
            self.assertEqual(state["things"]["paper"]["since"], "s22.text.152")
            state["things"].pop("paper")
            keeper.restore_rejected_things(root, state, spec)
            self.assertNotIn("paper", state["things"])

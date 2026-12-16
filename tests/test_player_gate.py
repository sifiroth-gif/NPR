"""Regression cases for the prepublication and state-admission gates."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from rpg_engine import hot, player_gate

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "player_gate.json"


class PlayerGateTest(unittest.TestCase):
    def cases(self):
        return json.loads(FIXTURES.read_text(encoding="utf-8"))

    def test_python_fixture_contract(self):
        for case in self.cases():
            with self.subTest(case=case["name"]):
                result = player_gate.inspect(case["turn"])
                self.assertEqual(result["ok"], case["ok"], result)

    @unittest.skipUnless(shutil.which("node"), "optional JS runtime")
    def test_js_and_python_have_same_verdict(self):
        runner = ("const fs=require('fs');const gate=eval(fs.readFileSync(process.argv[1],'utf8'));"
                  "const rows=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));"
                  "console.log(JSON.stringify(rows.map(r=>gate(r.turn).ok)));")
        out = subprocess.check_output(["node", "-e", runner,
            str(ROOT/"rpg_engine"/"player_gate.js"), str(FIXTURES)], text=True)
        self.assertEqual(json.loads(out), [r["ok"] for r in self.cases()])

    def test_cutover_does_not_reject_old_sources(self):
        t = {"schema": "npr-turn/2", "id": "s34.text.051",
             "at": "0023-04-01T22:47:08", "place": "XIII", "player": "Да",
             "gm": "**Гин:** — Понятно.", "d": {"scene": {}}}
        hot.validate_turn(t)
        t["id"] = "s34.text.053"
        with self.assertRaises(hot.TurnError):
            hot.validate_turn(t)
        t["gm"] = "**Мугами Шики:** — Да."
        hot.validate_turn(t)

    def test_ooc_does_not_require_game_speech(self):
        t = {"schema": "npr-turn/2", "kind": "ooc", "id": "s34.text.053",
             "at": "0023-04-01T22:47:08", "player": "Мастеру: вопрос"}
        self.assertFalse(player_gate.required(t))
        hot.validate_turn(t)

    def test_continue_until_event_is_pacing_not_character_speech(self):
        turn = {"id": "s47.text.010",
                "player": "Дальше до события не обязательно сюжетного",
                "gm": "Секретарь вернулся с ответом.",
                "coverage": {"mode": "semantic-v1", "review": {
                    "faithful": True, "no_new_choices": True, "reason": "Команда темпа"},
                    "units": []}}
        self.assertTrue(player_gate.inspect(turn)["ok"])
        turn["player"] = "Дальше по игре до события. Ничего же не происходит как такового"
        self.assertTrue(player_gate.inspect(turn)["ok"])
        turn["player"] = "Дальше до события мы не успеем."
        self.assertFalse(player_gate.inspect(turn)["ok"])

    def test_explicit_speech_delegation_does_not_create_player_dialogue(self):
        turn = {"id": "s47.text.017",
                "player": "Дальше можешь использовать право управлять речью шики",
                "gm": "— Мне нужна помощь, — ***сказал Шики.***",
                "coverage": {"mode": "semantic-v1", "review": {
                    "faithful": True, "no_new_choices": True, "reason": "Речь делегирована"},
                    "units": []}}
        self.assertTrue(player_gate.inspect(turn)["ok"])
        if shutil.which("node"):
            runner = "const fs=require('fs');const gate=eval(fs.readFileSync(process.argv[1],'utf8'));console.log(JSON.stringify(gate(JSON.parse(process.argv[2])).ok));"
            out = subprocess.check_output(["node", "-e", runner,
                str(ROOT/"rpg_engine"/"player_gate.js"), json.dumps(turn)], text=True)
            self.assertTrue(json.loads(out))
        turn["coverage"]["review"]["no_new_choices"] = False
        self.assertFalse(player_gate.inspect(turn)["ok"])

    def test_missing_action_evidence_blocks_admission(self):
        t = {"schema": "npr-turn/2", "id": "s34.text.053",
             "at": "0023-04-01T22:47:08", "place": "XIII", "player": "#смешок#",
             "gm": "Шики усмехнулся.", "d": {"scene": {}}}
        with self.assertRaises(hot.TurnError):
            hot.validate_turn(t)
        t["coverage"] = {"actions": [{"source": "смешок",
                          "evidence": "Шики усмехнулся.", "outcome": "done"}]}
        hot.validate_turn(t)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for the fail-closed literary receipt; not a taste metric."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from rpg_engine import hot, literary_gate, player_gate, scene_pipeline

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/literary_gate.json"

def cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))

class LiteraryGateTest(unittest.TestCase):
    def test_receipt_and_state_admission(self):
        for row in cases():
            turn, expected = row["turn"], row["ok"]
            with self.subTest(name=row["name"]):
                self.assertEqual(literary_gate.inspect(turn)["ok"], expected)
                self.assertEqual(player_gate.inspect(turn)["ok"], expected)
                turn = dict(turn, schema="npr-turn/2", at="0028-09-12T20:06:00",
                            place="Дом", d={"scene": {}})
                if expected:
                    hot.validate_turn(turn)
                else:
                    with self.assertRaises(hot.TurnError):
                        hot.validate_turn(turn)

    @unittest.skipUnless(shutil.which("node"), "optional JS runtime")
    def test_js_python_agree(self):
        runner = ("const fs=require('fs');const gate=eval(fs.readFileSync(process.argv[1],'utf8'));"
                  "const rows=JSON.parse(fs.readFileSync(0,'utf8'));"
                  "console.log(JSON.stringify(rows.map(r=>gate(r.turn).ok)));")
        rows = cases()
        out = subprocess.check_output(["node", "-e", runner, str(ROOT/"rpg_engine/player_gate.js")],
                                      input=json.dumps(rows,ensure_ascii=False), text=True)
        self.assertEqual(json.loads(out), [r["ok"] for r in rows])

    def test_anchors_are_from_actual_reference(self):
        text = (ROOT / "skills/dark-literary-gm/references/horror-masters.md").read_text(encoding="utf-8")
        for excerpt in literary_gate.REFERENCES.values():
            self.assertIn(excerpt, text)

    def test_critic_rejects_rewrites_then_accepts(self):
        turn = cases()[0]["turn"]
        accepted = turn["coverage"]["literary"]
        weak = "— Всё будет хорошо, — улыбнулась Карин.\n\n**Ход Шики.**"
        calls = []
        def ask(role, system, data):
            calls.append(role)
            if role == "writer":
                return weak if len(calls) == 1 else turn["gm"]
            r = copy.deepcopy(accepted)
            if data["gm"] == weak:
                r["checks"]["voice"] = {"ok": False, "reason": "Безликое утешение, нет индивидуальной речи.", "quote": "Всё будет хорошо"}
            return json.dumps(r, ensure_ascii=False)
        gm, receipt = scene_pipeline._write_reviewed(turn, {"context": {}}, ask)
        self.assertEqual(calls, ["writer","critic","writer","critic"])
        self.assertEqual(gm, turn["gm"])
        self.assertEqual(receipt["text_sha256"], hashlib.sha256(gm.encode()).hexdigest())

    def test_repeated_rejection_fails(self):
        turn = cases()[0]["turn"]
        receipt = copy.deepcopy(turn["coverage"]["literary"])
        receipt["checks"]["voice"]["ok"] = False
        calls = []
        def ask(role, *args):
            calls.append(role)
            return turn["gm"] if role == "writer" else json.dumps(receipt)
        with self.assertRaisesRegex(ValueError, "LITERARY_GATE"):
            scene_pipeline._write_reviewed(turn, {"context": {}}, ask)
        self.assertEqual(calls, ["writer","critic"] * 3)

    def test_retired_boundary(self):
        for ident, expected in (("s44.text.026", False), ("s44.text.027", True), ("s45.text.001", True)):
            turn = copy.deepcopy(cases()[0]["turn"])
            turn["id"] = ident
            turn["coverage"].pop("literary", None)
            self.assertEqual(literary_gate.inspect(turn)["ok"], expected)
            if expected:
                self.assertTrue(player_gate.inspect(turn)["ok"])

    def test_explicit_mixed_player_ooc_boundary(self):
        turn = {"id":"s44.text.030","player":"Да, пожалуйста. Мастеру: добавь ремарки.",
                "gm":"— Да, пожалуйста, — *сказал Шики.*\n\n**Ход Шики.**",
                "coverage":{"mode":"semantic-v1","review":{"faithful":True,"no_new_choices":True,
                  "reason":"Согласие сохранено, режиссёрское замечание не произносится."},
                  "units":[{"source":"Да, пожалуйста.","evidence":"— Да, пожалуйста, — *сказал Шики.*",
                            "meaning":"Согласие игрока."}]}}
        self.assertTrue(player_gate.inspect(turn)["ok"])
        self.assertFalse(player_gate.inspect(dict(turn,id="s44.text.029"))["ok"])
        if shutil.which("node"):
            runner = "const fs=require('fs');const gate=eval(fs.readFileSync(process.argv[1],'utf8'));console.log(JSON.stringify(gate(JSON.parse(fs.readFileSync(0,'utf8'))).ok))"
            out=subprocess.check_output(["node","-e",runner,str(ROOT/"rpg_engine/player_gate.js")],input=json.dumps(turn,ensure_ascii=False),text=True)
            self.assertTrue(json.loads(out))

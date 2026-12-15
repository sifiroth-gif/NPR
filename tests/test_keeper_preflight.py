import json
import shutil
import subprocess
import unittest
from pathlib import Path
from rpg_engine import directives

ROOT=Path(__file__).resolve().parents[1]
def row(player,quote,kind="add",**kw):
    return {"id":"s44.text.044","player":player,"d":{"directive_ops":[
        dict(op=kind,quote=quote,text=quote,**kw)]}}
CASES=[
    (row("#всех вылечить и мастеру: если сцена состояние из множества действий пиши развернутые сцены#",
         "если сцена состояние из множества действий пиши развернутые сцены"),False),
    (row("#иду в дом и мастеру: впредь пиши сцены подробно#","впредь пиши сцены подробно"),True),
    (row("#иду в дом#","впредь пиши сцены подробно"),False),
    (row("#мастеру: всегда пиши только сейчас#","всегда пиши только сейчас"),False),
    (row("#мастеру: впредь пиши сцены подробно#","впредь пиши сцены подробно",scope="general"),False),
    (row("#мастеру: впредь пиши сцены подробно#","впредь пиши сцены подробно",scope=None),False),
    (row("#мастеру: для всех игр впредь пиши сцены подробно#","для всех игр впредь пиши сцены подробно",scope="general"),True),
]
class KeeperPreflightTest(unittest.TestCase):
    def test_python(self):
        for turn,ok in CASES:
            if ok:
                self.assertTrue(directives.validate_ops(turn))
            else:
                with self.assertRaises(ValueError):
                    directives.validate_ops(turn)
    @unittest.skipUnless(shutil.which("node"),"optional JS")
    def test_js_same_verdict(self):
        cmd="const fs=require('fs');const gate=eval(fs.readFileSync(process.argv[1],'utf8'));const t=JSON.parse(fs.readFileSync(0,'utf8'));console.log(JSON.stringify(t.map(x=>gate.directiveErrors(x).length===0)));"
        out=subprocess.check_output(["node","-e",cmd,str(ROOT/"rpg_engine/player_gate.js")],input=json.dumps([t for t,_ in CASES]),text=True)
        self.assertEqual(json.loads(out),[ok for _,ok in CASES])

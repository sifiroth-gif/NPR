import json
import tempfile
import unittest
from pathlib import Path
from rpg_engine import qwen_assist as q, qwen_bridge as b

class QwenBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        (self.root/"recovery").mkdir()
        self.archive=self.root/"archive/turns/s44"
        self.archive.mkdir(parents=True)
        for i in (38,39,40):
            ident=f"s44.text.{i:03}"
            (self.archive/f"{ident}.md").write_text(f"# Ход `{ident}`\n\n## Игрок\nSECRET-PLAYER\n\n## Ведущий\nМира обещала прийти в субботу.\n",encoding="utf-8")
        self.pack={"cursor":"s44.text.040","place":"Дом","fold_errors":[]}
        self.save_pack()
    def save_pack(self):
        (self.root/"recovery/NEXT.json").write_text(json.dumps(self.pack),encoding="utf-8")
    def receipt(self):
        req=b.prepare(self.root,"shiki: s44.text.040")
        self.assertIsNotNone(req)
        self.assertNotIn("SECRET-PLAYER",str(req))
        item={"kind":"npc","source":"s44.text.040","quote":"Мира обещала прийти в субботу.","note":"Помнить об обещании."}
        receipt=b.seal(req,q.validate(req["request"],{"items":[item]}))
        return receipt
    def install(self,r):
        (self.root/b.SIDE).write_text(json.dumps(r),encoding="utf-8")
    def test_prepare_and_publish(self):
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.039"))
        r=self.receipt()
        self.assertTrue(b.can_publish(self.root,r))
        self.install(r)
        self.assertFalse(b.can_publish(self.root,r))
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.040"))
        self.assertEqual(len(b.advice_for_pack(self.root,self.pack)["items"]),1)
    def test_stale_location_session_and_errors(self):
        self.install(self.receipt())
        for patch in ({"cursor":"s44.text.061"},{"cursor":"s45.text.001"},{"place":"Улица"},{"fold_errors":["bad"]},{"state_errors":["bad"]}):
            self.assertIsNone(b.advice_for_pack(self.root,dict(self.pack,**patch)))
        self.assertIsNotNone(b.advice_for_pack(self.root,dict(self.pack,cursor="s44.text.041")))
    def test_changed_source_and_malformed_receipt(self):
        r=self.receipt()
        self.install(r)
        (self.archive/"s44.text.040.md").write_text("# Ход `s44.text.040`\n\n## Ведущий\nМира передумала.",encoding="utf-8")
        self.assertIsNone(b.advice_for_pack(self.root,self.pack))
        self.install({"garbage":True})
        self.assertIsNone(b.advice_for_pack(self.root,self.pack))
    def test_missing_anchor(self):
        (self.archive/"s44.text.040.md").unlink()
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.040"))

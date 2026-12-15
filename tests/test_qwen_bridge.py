import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from rpg_engine import qwen_assist as q, qwen_bridge as b

class QwenBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        (self.root/"recovery").mkdir()
        for ident in ("s44.text.038","s44.text.039","s44.text.040","s12.text.007"):
            session=ident.split(".")[0]
            folder=self.root/"archive/turns"/session
            folder.mkdir(parents=True,exist_ok=True)
            (folder/f"{ident}.md").write_text(f"# Ход \x60{ident}\x60\n\n## Игрок\nSECRET-PLAYER\n\n## Ведущий\nМира обещала прийти в субботу.\n",encoding="utf-8")
        self.pack={"cursor":"s44.text.040","place":"Дом","fold_errors":[]}
        self.save_pack()
    def save_pack(self):
        (self.root/"recovery/NEXT.json").write_text(json.dumps(self.pack),encoding="utf-8")
    def receipt(self, empty=False):
        with patch.object(b,"_semantic",return_value=["s12.text.007"]):
            req=b.prepare(self.root,"shiki: s44.text.040")
        self.assertIsNotNone(req)
        self.assertNotIn("SECRET-PLAYER",str(req))
        self.assertEqual(req["selection"]["s12.text.007"],"e5")
        item={"kind":"followup","source":"s44.text.040","quote":"Мира обещала прийти в субботу."}
        return b.seal(req,q.validate(req["request"],{"items":[] if empty else [item]}))
    def install(self,r):
        (self.root/b.SIDE).write_text(json.dumps(r),encoding="utf-8")
    def test_prepare_and_publish(self):
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.034"))  # more than START_LAG behind
        self.assertIsNotNone(b.prepare(self.root,"shiki: s44.text.039"))
        r=self.receipt()
        self.assertTrue(b.can_publish(self.root,r))
        self.install(r)
        self.assertFalse(b.can_publish(self.root,r))
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.040"))
        self.assertEqual(len(b.advice_for_pack(self.root,self.pack)["items"]),1)
    def test_expiry_session_and_errors(self):
        self.install(self.receipt())
        for patch_ in ({"cursor":"s44.text.051"},{"cursor":"s45.text.001"},{"fold_errors":["bad"]},{"state_errors":["bad"]}):
            self.assertIsNone(b.advice_for_pack(self.root,dict(self.pack,**patch_)))
        self.assertIsNotNone(b.advice_for_pack(self.root,dict(self.pack,cursor="s44.text.041",place="Улица")))
    def test_changed_source_and_malformed_receipt(self):
        r=self.receipt()
        self.install(r)
        (self.root/"archive/turns/s44/s44.text.040.md").write_text("# Ход \x60s44.text.040\x60\n\n## Ведущий\nМира передумала.",encoding="utf-8")
        self.assertIsNone(b.advice_for_pack(self.root,self.pack))
        self.install({"garbage":True})
        self.assertIsNone(b.advice_for_pack(self.root,self.pack))
    def test_missing_anchor(self):
        (self.root/"archive/turns/s44/s44.text.040.md").unlink()
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.040"))
    def test_empty_is_valid_and_not_attached(self):
        r=self.receipt(empty=True)
        self.assertTrue(b.can_publish(self.root,r))
        self.install(r)
        self.assertIsNone(b.advice_for_pack(self.root,self.pack))
        self.assertIsNone(b.prepare(self.root,"shiki: s44.text.040"))
    def test_bad_evidence_or_free_claim(self):
        req=q.packet("s44.text.040",{"a":"Мира обещала прийти в субботу.","b":"Мира отказалась от встречи."},task="prepare")
        good={"kind":"conflict","source":"a","quote":"Мира обещала прийти в субботу.","other_source":"b","other_quote":"Мира отказалась от встречи."}
        self.assertEqual(len(q.validate(req,{"items":[good]})["items"]),1)
        for bad in (dict(good,note="Мира пришла."),dict(good,other_source="a"),dict(good,quote="Мира точно пришла.")):
            with self.assertRaises(ValueError):
                q.validate(req,{"items":[bad]})
    def test_e5_optional(self):
        with patch.object(b,"_semantic",return_value=[]):
            req=b.prepare(self.root,"shiki: s44.text.040")
        self.assertIsNotNone(req)
        self.assertNotIn("e5",req["selection"].values())

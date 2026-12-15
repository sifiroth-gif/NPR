import unittest
from rpg_engine import qwen_assist as q

class QwenAssistTests(unittest.TestCase):
    def setUp(self):
        self.req=q.packet("s44.text.040",{"x":"Мира придёт в субботу, если будет свободна."})
        self.item={"kind":"npc","source":"x","quote":"Мира придёт в субботу","note":"Проверить условие."}
    def test_schedule(self):
        self.assertTrue(q.due("s44.text.040"))
        self.assertTrue(q.due("s44.text.041"))
        self.assertTrue(q.due("s45.text.001"))
        self.assertFalse(q.due("not-a-turn"))
        self.assertFalse(q.due("s44.text.000"))
    def test_binding(self):
        receipt=q.validate(self.req,{"items":[self.item]})
        self.assertEqual(q.usable(receipt,self.req),[self.item])
        self.assertEqual(q.usable(receipt,q.packet("s44.text.041",self.req["sources"])),[])
        self.assertEqual(q.usable(receipt,q.packet("s44.text.040",{"x":"Мира передумала."})),[])
    def test_reject(self):
        for bad in [dict(self.item,source="y"),dict(self.item,quote="Мира пришла"),dict(self.item,kind="canonical"),dict(self.item,note="x"*361)]:
            with self.assertRaises(ValueError): q.validate(self.req,{"items":[bad]})
        with self.assertRaises(ValueError): q.validate(self.req,{"items":[self.item]*4})
        with self.assertRaises(ValueError): q.packet("s44.text.040",{"x":"я"*7000})
    def test_empty(self):
        self.assertEqual(q.usable(q.validate(self.req,{"items":[]}),self.req),[])

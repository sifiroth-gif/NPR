import unittest
from rpg_engine import reactions, fight

def turn(n, patch=None, rolls=None):
    return {"id":f"s45.text.{n:03}", "at":"0028-09-15T00:19:00", "place":"двор",
            "gm":"Оружие упало.", "d":{"fight":patch or {}, "rolls":rolls or []}}

def opening(n=29):
    return {"id":f"s45.text.{n:03}", "perception":"видит плечо", "position":"опора",
            "window":"может уйти", "attacks":[{"key":"a","by":"enemy","skill":"taijutsu",
             "threat":"удар","risk":"рана"}]}

class ReactionTest(unittest.TestCase):
    def setUp(self):
        self.op=opening()
        self.t=turn(29,{"reaction":{"open":self.op}})
        self.window=reactions.transition(None,self.t)
        self.res={"id":self.window["id"],"mode":"response","action":"уклоняюсь"}
        self.roll={"reaction_id":self.window["id"],"attack":"a","by":"enemy","vs":"shiki",
                   "skill":"taijutsu","vs_skill":"reaction","risk":"рана","value":12,"cat":4}

    def test_roundtrip(self):
        self.assertEqual(self.window["attacks"],self.op["attacks"])
        self.assertIsNone(reactions.transition(self.window,turn(30,{"reaction":{"resolve":self.res}},[self.roll])))
        self.assertEqual(reactions.transition(self.window,{"kind":"ooc"}),self.window)

    def test_refuse_missing_double_changed(self):
        with self.assertRaises(ValueError): reactions.transition(self.window,turn(30))
        for bad in ([self.roll,self.roll],[],[{**self.roll,"risk":"другое"}]):
            with self.assertRaises(ValueError):
                reactions.transition(self.window,turn(30,{"reaction":{"resolve":self.res}},bad))
        with self.assertRaises(ValueError): reactions.transition(None,turn(30,{},[self.roll]))

    def test_open_no_injury(self):
        with self.assertRaises(ValueError):
            reactions.transition(None,turn(29,{"reaction":{"open":self.op},"wounds":[{"who":"shiki"}]}))

    def test_immediate_and_historical(self):
        r={"by":"enemy","vs":"shiki","skill":"taijutsu"}
        self.assertIsNone(reactions.transition(None,turn(28,{},[r])))
        with self.assertRaises(ValueError): reactions.transition(None,turn(29,{},[r]))
        self.assertIsNone(reactions.transition(None,turn(29,{},[{**r,"reaction_mode":"reflex",
                         "reaction_reason":"видит слишком поздно","vs_skill":"reaction","value":12,"cat":4}])))

    def test_cancel_and_chain(self):
        res={**self.res,"cancelled":[{"attack":"a","reason":"потерял оружие","evidence":"Оружие упало."}]}
        w=reactions.transition(self.window,turn(30,{"reaction":{"resolve":res,"open":opening(30)}}))
        self.assertEqual(w["id"],"s45.text.030")

    def test_persistence(self):
        h={"cursor":{"id":"s45.text.028","at":"0028-09-15T00:19:00"},
           "shiki":{"stats":{"taijutsu":4.5},"chakra":{"value":80,"at":"0028-09-15T00:19:00"}}}
        t=turn(29,{"start":{"id":"test"},"foes":{"enemy":{"name":"Enemy","rank":"jonin"}},
                   "reaction":{"open":self.op}})
        fight.apply(h,t["d"],t,[12]*12)
        active=h["_fight"]["active"]
        self.assertEqual(active["reaction_window"]["id"],t["id"])
        self.assertEqual(fight.brief(h)["active"]["reaction_window"],active["reaction_window"])
        n=active["exchanges"]
        r={**self.res,"cancelled":[{"attack":"a","reason":"потерял оружие","evidence":"Оружие упало."}]}
        t2=turn(30,{"reaction":{"resolve":r}})
        fight.apply(h,t2["d"],t2,[12]*12)
        self.assertNotIn("reaction_window",active)
        self.assertEqual(active["exchanges"],n)

    def test_roll_resolves_once(self):
        h={"cursor":{"id":"s45.text.028","at":"0028-09-15T00:19:00"},
           "shiki":{"stats":{"taijutsu":4.5},"chakra":{"value":80,"at":"0028-09-15T00:19:00"}}}
        t=turn(29,{"start":{"id":"test"},"foes":{"enemy":{"name":"Enemy","rank":"jonin"}},
                   "reaction":{"open":self.op}})
        fight.apply(h,t["d"],t,[12]*12)
        active=h["_fight"]["active"]
        self.assertEqual(active["rolls"],[])
        roll={**self.roll,"what":"удар","axes":{"C":0,"D":0,"E":0}}
        calc=fight.resolve(h,roll)
        roll["cat"]=fight.bands.from_die(calc["band"],12)
        t2=turn(30,{"reaction":{"resolve":self.res}},[roll])
        fight.apply(h,t2["d"],t2,[12]*12)
        self.assertNotIn("reaction_window",active)
        self.assertEqual(len(active["rolls"]),1)
        self.assertEqual(active["rolls"][0]["cat"],roll["cat"])

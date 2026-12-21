import json, tempfile, unittest
import rpg_core as g

class CoreTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=self.temp.name
        self.c=g.create(self.root,{"title":"Test","world":"Test world","initial":"Door","hero":{"name":"A","stats":{"Perception":3},"skills":{"Search":2},"resources":{"HP":{"value":10,"max":10}},"inventory":["key"]}})
        self.id=self.c["id"]
    def tearDown(self):self.temp.cleanup()
    def start(self,action="search",hidden=False):
        p=g.begin(self.root,self.id,action)
        checks={"checks":[{"id":"c1","reason":"door","formula":"2d6+1","stat":"Perception","skill":"Search","modifier":-1,"target":12,"hidden":hidden}]}
        p=g.plan(self.root,self.id,p["id"],json.dumps(checks))
        return p
    def test_create_and_list_without_model(self):
        self.assertEqual(g.listing(self.root)[0]["hero"],"A")
        self.assertEqual(g.load(self.root,self.id)["hero"]["stats"],{"Perception":3})
    def test_roll_real_range_and_persist(self):
        p=self.start();q=json.loads(p["user"])["checks"][0]
        self.assertEqual(len(q["rolls"]),2)
        self.assertTrue(all(1<=n<=6 for n in q["rolls"]))
        self.assertEqual(q["total"],sum(q["rolls"])+5)
        self.assertEqual(q["success"],q["total"]>=12)
        self.assertEqual(g.begin(self.root,self.id,"search"),p)
        self.assertEqual(g.plan(self.root,self.id,p["id"],"invalid replacement"),p)
        with self.assertRaises(ValueError):g.discard(self.root,self.id)
    def test_commit_and_no_double_write(self):
        p=self.start();raw=json.dumps({"scene":"Door opens","delta":{"resources":{"HP":-2},"items_remove":["key"],"minutes":3}})
        c=g.finish(self.root,self.id,p["id"],raw)
        self.assertEqual(c["hero"]["resources"]["HP"]["value"],8)
        self.assertEqual(c["minutes"],3)
        self.assertEqual(len(c["turns"]),1)
        self.assertEqual(g.finish(self.root,self.id,p["id"],raw),c)
        self.assertEqual(g.load(self.root,self.id)["revision"],1)
    def test_hidden_and_bad_delta_rollback(self):
        p=self.start(hidden=True)
        with self.assertRaises(ValueError):g.finish(self.root,self.id,p["id"],json.dumps({"scene":"Bad","delta":{"resources":{"HP":-100}}}))
        self.assertEqual(g.load(self.root,self.id)["hero"]["resources"]["HP"]["value"],10)
        self.assertEqual(g.begin(self.root,self.id,"search"),p)
        with self.assertRaises(ValueError):g.finish(self.root,self.id,p["id"],json.dumps({"scene":"Bad","delta":{"rolls":[20]}}))
        c=g.finish(self.root,self.id,p["id"],json.dumps({"scene":"Quiet","delta":{}}))
        self.assertEqual(c["turns"][0]["checks"],[])
        self.assertTrue(g.load(self.root,self.id)["turns"][0]["checks"][0]["hidden"])
    def test_invalid_checks_do_not_roll(self):
        p=g.begin(self.root,self.id,"look")
        with self.assertRaises(ValueError):g.plan(self.root,self.id,p["id"],json.dumps({"checks":[{"id":"bad","reason":"bad","formula":"100d6","target":1}]}))
        self.assertNotIn("results",g.load(self.root,self.id)["pending"])
    def test_ooc_no_resource_changes(self):
        p=g.begin(self.root,self.id,"question","ooc")
        self.assertEqual(p["phase"],"write")
        with self.assertRaises(ValueError):g.finish(self.root,self.id,p["id"],json.dumps({"scene":"answer","delta":{"minutes":1}}))
        c=g.finish(self.root,self.id,p["id"],json.dumps({"scene":"answer","delta":{}}))
        self.assertEqual(c["minutes"],0)
    def test_backup_restore_delete(self):
        p=self.start();c=g.finish(self.root,self.id,p["id"],json.dumps({"scene":"done","delta":{}}))
        backup=g.load(self.root,self.id);restored=g.restore(self.root,backup)
        self.assertNotEqual(restored["id"],self.id)
        self.assertEqual(restored["turns"],c["turns"])
        g.dispatch(self.root,"delete",json.dumps({"id":self.id}))
        self.assertEqual(len(g.listing(self.root)),1)
    def test_empty_checks(self):
        p=g.begin(self.root,self.id,"sit")
        p=g.plan(self.root,self.id,p["id"],'{"checks":[]}')
        self.assertEqual(p["phase"],"write")
        self.assertEqual(json.loads(p["user"])["checks"],[])
        c=g.finish(self.root,self.id,p["id"],'{"scene":"Sits.","delta":{}}')
        self.assertEqual(c["turns"][0]["checks"],[])
    def test_path_guard(self):
        with self.assertRaises(ValueError):g.load(self.root,"../other")

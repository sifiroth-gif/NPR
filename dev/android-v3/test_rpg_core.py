import json, tempfile, unittest
import rpg_core as g

class CoreTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=self.temp.name
        self.c=g.create(self.root,{"title":"Test","story_mode":"reactive","world":"Test world","initial":"Door","hero":{"name":"A","stats":{"Perception":3},"skills":{"Search":2},"resources":{"HP":{"value":10,"max":10}},"inventory":["key"]}})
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

class StoryTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=self.temp.name
        self.base={"title":"Test","hero":{"name":"A","stats":{"Perception":3,"Will":2},"skills":{"Search":2},"resources":{"HP":{"value":10,"max":10}}}}
    def tearDown(self):self.temp.cleanup()
    def test_preset_rejects_excess_value_and_budget(self):
        for stats in ({"Perception":999999},{"P":3,"W":3,"S":3},{"P":-1}):
            p=g.clone(self.base);p["hero"]["stats"]=stats
            with self.assertRaises(ValueError):g.create(self.root,p)
        p=g.clone(self.base);p["hero"]["resources"]["HP"]={"value":999999,"max":999999}
        with self.assertRaises(ValueError):g.create(self.root,p)
        p=g.clone(self.base);p["hero"]["skills"]={"S":3}
        with self.assertRaises(ValueError):g.create(self.root,p)
        p=g.clone(self.base);p["preset"]="legendary";p["hero"]["stats"]={"P":8,"W":8,"S":8}
        self.assertEqual(g.create(self.root,p)["preset"],"legendary")
    def test_hidden_story_persistence_and_due_review(self):
        c=g.create(self.root,self.base);cid=c["id"]
        p=g.begin(self.root,cid,"wait");self.assertEqual(p["phase"],"story")
        with self.assertRaises(ValueError):g.plan(self.root,cid,p["id"],'{"checks":[]}')
        with self.assertRaises(ValueError):g.story(self.root,cid,p["id"],'{}')
        st={"premise":"Test premise","world":"Secret world","opening":"A door",
            "actors":[{"name":"N","goal":"find door","means":"map","relationship":"neutral"},{"name":"M","goal":"close door","means":"key","relationship":"opposed"}],
            "threads":[{"id":"one","question":"What opens?","stakes":"door","next_move":"search","condition":"if a map exists","review_at":0},
            {"id":"two","question":"What closes?","stakes":"key","next_move":"wait","condition":"if N acts","review_at":60}]}
        p=g.story(self.root,cid,p["id"],json.dumps(st));self.assertEqual(p["phase"],"plan")
        self.assertEqual(g.story(self.root,cid,p["id"],'{}'),p)
        self.assertNotIn("story",g.public(g.load(self.root,cid)))
        p=g.plan(self.root,cid,p["id"],'{"checks":[]}')
        self.assertEqual(json.loads(p["user"])["pending_story_review"],["one"])
        with self.assertRaises(ValueError):g.finish(self.root,cid,p["id"],'{"scene":"Wait","delta":{"minutes":1}}')
        self.assertEqual(g.load(self.root,cid)["minutes"],0)
        self.assertEqual(g.begin(self.root,cid,"wait"),p)
        update={"id":"one","state":"active","next_move":"look for map","condition":"if travel possible","review_at":60,"reason":"N has no map yet"}
        c=g.finish(self.root,cid,p["id"],json.dumps({"scene":"Wait","delta":{"minutes":1,"story_updates":[update]}}))
        self.assertTrue(c["story_ready"])
        self.assertNotIn("story_updates",c["turns"][-1]["delta"])
        self.assertEqual(g.load(self.root,cid)["story"]["threads"][0]["review_at"],60)
    def test_progression_cap(self):
        p=g.clone(self.base);p["story_mode"]="reactive";c=g.create(self.root,p);cid=c["id"]
        packet=g.begin(self.root,cid,"train");packet=g.plan(self.root,cid,packet["id"],'{"checks":[]}')
        with self.assertRaises(ValueError):g.finish(self.root,cid,packet["id"],'{"scene":"train","delta":{"stats":{"Perception":1}}}')
        self.assertEqual(g.load(self.root,cid)["hero"]["stats"]["Perception"],3)


class AndroidCreationBridgeTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=self.temp.name
        self.base={"title":"Новая история","genre":"Фэнтези","preset":"legendary",
            "world":"Мир","world_details":{"era":"Средневековье"},
            "hero":{"name":"Герой","bio":"История героя","details":{"age":"42"},
            "stats":{"Сила":8,"Воля":8,"Ловкость":8},"skills":{},
            "resources":{"Здоровье":{"value":400,"max":400}},"inventory":[]}}
    def tearDown(self):self.temp.cleanup()
    def call(self,op,data):
        return json.loads(g.dispatch_safe(self.root,op,json.dumps(data,ensure_ascii=False)))
    def test_legendary_health_400_through_actual_bridge(self):
        self.assertTrue(self.call("validate_create",self.base)["ok"])
        self.assertEqual(self.call("list",{})["value"],[])
        result=self.call("create",self.base)
        self.assertTrue(result["ok"],result)
        c=result["value"];self.assertEqual(c["hero"]["resources"]["Здоровье"],{"value":400,"max":400})
        self.assertEqual(self.call("get",{"id":c["id"]})["value"],c)
    def test_field_specific_errors_no_partial_save(self):
        for field in ("title","name","location"):
            p=g.clone(self.base)
            if field=="name":p["hero"][field]="Я"*101
            else:p[field]="Я"*(241 if field=="location" else 101)
            result=self.call("create",p)
            self.assertFalse(result["ok"])
            self.assertEqual(result["code"],"creation_text:"+field+":"+str(240 if field=="location" else 100))
        self.assertEqual(self.call("list",{})["value"],[])
    def test_resource_error_is_not_generic_python_exception(self):
        p=g.clone(self.base);p["hero"]["resources"]["Здоровье"]["max"]=399
        self.assertEqual(self.call("create",p),{"ok":False,"code":"creation_resources:1000"})
    def test_malformed_input_and_storage_failure_are_safe(self):
        self.assertEqual(self.call("create",{}),{"ok":False,"code":"engine_data_shape"})
        from unittest.mock import patch
        with patch.object(g,"save",side_effect=OSError(28,"private path")):
            result=self.call("create",self.base)
        self.assertEqual(result,{"ok":False,"code":"storage_error:28"})
        self.assertEqual(self.call("list",{})["value"],[])

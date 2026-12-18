import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rpg_engine import associative_memory as am, temporal_memory, history_access
from rpg_engine.agent_api import sha_text


class Memory:
    def __init__(self, path, rows):
        self.state = Path(path)
        self.rows = {r["id"]:r for r in rows}
        self.versions = {}
        self.ctx = SimpleNamespace(nxt={"cursor":"s47.text.037"},
                    episode=SimpleNamespace(record=self.rows.get, local={}), world={})
    def scene(self, ident):
        row = am.source_record(self, ident)
        return {"gm":row["gm"]} if row else None


def row(ident, gm, **kw):
    return {"id":ident,"gm":gm,"kind":"play","place":"Дом","at":"0028-09-16T19:29:00",**kw}


class AssociativeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.memory = Memory(tmp.name, [
            row("s10.text.001","Рику парус лодка"),
            row("s10.text.002","Рику испытал лодку"),
            row("s20.text.001","Рику обсуждал балласт"),
            row("s47.text.037","Рику парус балласт"),
            row("s47.text.038","Рику парус балласт будущее"),
            row("s30.text.001","Рику парус балласт",kind="ooc")])
        self.lex = {"s10.text.001":2,"s20.text.001":2,"s47.text.037":3,"s47.text.038":9,"s30.text.001":9}

    def test_instruction_about_single_change_is_not_a_request_for_history(self):
        self.assertIsNone(am.WIDE.search("Я не хочу, чтобы ты менял сразу всё."))
        for query in ("Как менялся план?", "Когда ты менял парус?", "история лодки"):
            self.assertIsNotNone(am.WIDE.search(query))

    def test_candidate_union_and_cursor(self):
        with patch.object(am,"_advanced",return_value=({},{"s10.text.002":.9},{})):
            ordered,reasons = am.ranked(self.memory,"Рику парус балласт",self.lex)
        self.assertIn("s10.text.002",ordered)
        self.assertIn("semantic",reasons["s10.text.002"])
        self.assertNotIn("s47.text.038",ordered)
        self.assertNotIn("s30.text.001",ordered)

    def test_retracted_primary_is_not_returned(self):
        r=self.memory.rows["s47.text.037"]
        self.memory.versions={r["id"]:[history_access.turn_digest(r)]}
        selected,_,_=am.select(self.memory,"Рику парус",self.lex,{})
        self.assertNotIn(r["id"],selected)

    def test_explicit_session_and_adaptive_context(self):
        selected,_,limit=am.select(self.memory,"сессия 10 Рику парус",self.lex,{})
        self.assertEqual(selected,["s10.text.001"])
        self.assertEqual(limit,3)
        selected,reasons,limit=am.select(self.memory,"контекст до и после",{},{"s10.text.001":{}})
        self.assertIn("s10.text.002",selected)
        self.assertEqual(reasons["s10.text.002"],["adjacent_same_place"])
        self.assertEqual(limit,8)

    def test_verified_associations_reject_stale_hash(self):
        a,b="s10.text.001","s20.text.001"
        fact={"turn":a,"kind":"relationship","status":"historical","text":"Связь",
              "actors":["riku"],"holder":None,"sources":[a,b],
              "hashes":{i:sha_text(self.memory.rows[i]["gm"]) for i in (a,b)}}
        with patch("rpg_engine.agent_memory.candidates",return_value=[fact]):
            self.assertEqual(am._verified_links(self.memory,[a]),{b:"verified_shared_source"})
            self.memory.rows[b]["gm"]="Изменено"
            self.assertEqual(am._verified_links(self.memory,[a]),{})

    def test_temporal_separates_claim_and_fact_and_hides_secret(self):
        a,b="s10.text.001","s20.text.001"
        fact={"id":"old","field":"place","value":"Дом","source":a,"visibility":"player_known",
              "valid_from":"0028-09-16","superseded_by":"new"}
        self.memory.ctx.world={"cast":{"riku":{"knowledge_provenance":[
            {"actor":"riku","claim":"Рассказ отца","source":a,"turn":b,"channel":"message"},
            {"actor":"other","claim":"Чужое знание","source":a,"turn":b},
            {"actor":"riku","claim":"Секрет","source":a,"turn":b,"visibility":"gm_only"}]}}}
        ledger={"entities":{"riku":{"facts":[fact,{**fact,"id":"secret","visibility":"gm_only"}]}}}
        with patch("rpg_engine.entity_memory.load",return_value=ledger):
            # Both the event and the acquisition must have been supplied.
            records=temporal_memory.view(self.memory,["riku"],allowed={a,b})["by_actor"]["riku"]
            without_acquisition=temporal_memory.view(self.memory,["riku"],allowed={a})["by_actor"]["riku"]
        self.assertEqual(len(without_acquisition),1)
        self.assertEqual([x["record_type"] for x in records],["world_fact","acquired_claim"])
        self.assertEqual(records[0]["status"],"superseded")
        self.assertEqual(records[1]["holder"],"riku")
        self.assertEqual(records[1]["turn"],b)

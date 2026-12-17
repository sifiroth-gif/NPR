import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace
from rpg_engine import entity_memory as em, temporal_memory as tm


A="s10.text.001"
B="s20.text.001"
D="s21.text.001"
START="0010-01-01T00:00:00"
CHANGE="0010-02-01T00:00:00"
RECORDED="0010-03-01T00:00:00"
OLD={"id":"old","field":"role","value":"учитель","source":A,"visibility":"player_known",
     "authority":"played","valid_from":START,"superseded_by":"new"}
NEW={"id":"new","field":"role","value":"советник","source":B,"visibility":"player_known",
     "authority":"played","valid_from":CHANGE,"recorded_at":RECORDED,"supersedes":["old"]}


class HistoricalValidityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rows={A:{"at":START},B:{"at":CHANGE},D:{"at":RECORDED}}
        self.memory=SimpleNamespace(state=Path(tmp.name),ctx=SimpleNamespace(
            nxt={"cursor":"s47.text.037"},world={"cursor":{"at":RECORDED},"cast":{"actor":{
                "knowledge_provenance":[{"actor":"actor","claim":"назначение","source":B,"turn":D}]}}},
            episode=SimpleNamespace(record=self.rows.get)),scene=self.rows.get)

    def test_explicit_transition_preserves_previous_value_and_current_view(self):
        self.assertEqual(em.historical_status(OLD,"0010-01-15T00:00:00",NEW),"within_recorded_window")
        self.assertEqual(em.historical_status(OLD,CHANGE,NEW),"outside_recorded_window")
        self.assertFalse(em.active_at(OLD,"0010-01-15T00:00:00"))
        ledger={"entities":{"actor":{"facts":[OLD,NEW]}}}
        self.assertEqual([x["id"] for x in em.current_view(ledger,["actor"],RECORDED)["actor"]["facts"]],["new"])

    def test_unknown_and_correction_are_not_historical_truth(self):
        for successor in (None,{**NEW,"authority":"player_correction"},
                          {**NEW,"valid_from":None},{**NEW,"supersedes":[]},
                          {**NEW,"field":"other"}):
            self.assertEqual(em.historical_status(OLD,START,successor),"superseded")
        self.assertEqual(em.historical_status({**OLD,"valid_from":None},START,NEW),"unknown_window")
        self.assertEqual(em.historical_status({"valid_from":START,"valid_until":CHANGE},CHANGE),"outside_recorded_window")
        self.assertEqual(em.historical_status({},START),"unknown_window")

    def test_explicit_earlier_end_wins(self):
        old={**OLD,"valid_until":"0010-01-20T00:00:00"}
        self.assertEqual(em.historical_status(old,"0010-01-25T00:00:00",NEW),"outside_recorded_window")

    def test_late_documentation_not_late_knowledge(self):
        ledger={"entities":{"actor":{"facts":[OLD,NEW]}}}
        with patch.object(em,"load",return_value=ledger):
            prior=tm.view(self.memory,["actor"],at="0010-01-15",allowed={A,B,D})
            later=tm.view(self.memory,["actor"],at="0010-02-15",allowed={A,B,D})
            known=tm.view(self.memory,["actor"],at="0010-03-01",allowed={A,B,D})
        self.assertEqual(prior["by_actor"]["actor"][0]["status"],"within_recorded_window")
        self.assertEqual(prior["by_actor"]["actor"][0]["replacement_evidence"]["source"],B)
        self.assertEqual(later["by_actor"]["actor"][1]["status"],"within_recorded_window")
        self.assertEqual(len(later["by_actor"]["actor"]),2)
        self.assertEqual(known["by_actor"]["actor"][-1]["record_type"],"acquired_claim")
        self.assertEqual(later["mode"],"retrospective_world")

    def test_history_selects_both_sources_and_no_secret_or_missing_evidence(self):
        for successor in (NEW,{**NEW,"visibility":"gm_only"},{**NEW,"source":"s20.text.099"}):
            with patch.object(em,"load",return_value={"entities":{"actor":{"facts":[OLD,successor]}}}):
                ids=tm.historical_sources(self.memory,["actor"],"0010-01-15")
                result=tm.view(self.memory,["actor"],at="0010-01-15",allowed={A})["by_actor"]["actor"][0]
                self.assertEqual(result["status"],"superseded")
                self.assertEqual(ids,[A,B] if successor is NEW else [])
                self.assertEqual(tm.historical_sources(self.memory,["actor"],"0010-01-15",limit=1),[])
                self.assertNotIn("replacement_evidence",result)

    def test_day_query_end_of_day(self):
        with patch.object(em,"load",return_value={"entities":{"actor":{"facts":[OLD,NEW]}}}):
            self.assertEqual(tm.historical_sources(self.memory,["actor"],"0010-02-01"),[B])

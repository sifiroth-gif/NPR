"""Functional continuity tests; never freeze particular author interests."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import author_direction as ad, author_experience as ae


class AuthorDirectionTests(unittest.TestCase):
    def setUp(self):
        src = {"commit": "a" * 40, "path": "archive/example.md", "blob": "b" * 40}
        self.memory = {"schema": ae.SCHEMA, "notes": [
            {"id": "example.note", "title": "Observation", "observation": "Observed",
             "sources": [src], "revisions": [
                {"date": "2026-12-29", "status": "working", "meaning": "Meaning",
                 "limits": "Example", "sources": [], "related": []}
             ]}
        ]}
        self.interest = {"date": "2026-12-29", "state": "interest",
                         "motive": "Explore", "aim": None, "reason": "Meaningful",
                         "continuation": None, "result": None,
                         "experience": [{"id": "example.note", "revision": 1}],
                         "sources": []}
        self.data = {"schema": ad.SCHEMA, "entries": [
            {"id": "example.direction", "scope": "writing", "title": "Example",
             "revisions": [self.interest]}
        ]}
        self.ident = "example.direction"

    def test_real_state_valid(self):
        memory = ae.load()
        data = ad.load(memory=memory)
        self.assertEqual(ad.validate(data, memory), data)

    def test_interest_not_implicitly_promoted(self):
        before = copy.deepcopy(self.data)
        self.assertEqual(ad.current(self.data, self.memory)[0]["state"], "interest")
        self.assertEqual(self.data, before)
        wrong = copy.deepcopy(self.data)
        wrong["entries"][0]["revisions"][0]["aim"] = "Automatic goal"
        with self.assertRaises(ValueError):
            ad.validate(wrong, self.memory)

    def test_pause_resume_reconsider_and_release(self):
        chosen = dict(self.interest, state="chosen", aim="Examine", continuation="Read")
        a = ad.append_revision(self.data, self.ident, chosen, self.memory)
        paused = dict(chosen, state="paused", reason="Competing aim", continuation="When appropriate")
        b = ad.append_revision(a, self.ident, paused, self.memory)
        self.assertEqual(ad.current(b, self.memory)[0]["state"], "paused")
        resumed = dict(chosen, aim="Different question", reason="Changed grounds")
        c = ad.append_revision(b, self.ident, resumed, self.memory)
        released = dict(resumed, state="released", reason="No longer meaningful",
                        continuation=None)
        d = ad.append_revision(c, self.ident, released, self.memory)
        self.assertEqual(ad.current(d, self.memory), [])
        self.assertEqual(len(ad.recall(d, self.ident, self.memory)["revisions"]), 5)
        self.assertEqual(ad.verify_transition(self.data, d, self.memory), d)
        self.assertEqual(len(self.data["entries"][0]["revisions"]), 1)

    def test_completion_requires_result_and_provenance(self):
        chosen = dict(self.interest, state="chosen", aim="Examine")
        a = ad.append_revision(self.data, self.ident, chosen, self.memory)
        complete = dict(chosen, state="fulfilled", result="Read and revised")
        b = ad.append_revision(a, self.ident, complete, self.memory)
        self.assertEqual(ad.current(b, self.memory), [])
        self.assertEqual(ad.recall(b, self.ident, self.memory)["revisions"][-1], complete)
        for bad in (dict(complete, result=None), dict(complete, experience=[])):
            with self.assertRaises(ValueError):
                ad.append_revision(a, self.ident, bad, self.memory)

    def test_experience_link_pins_revision(self):
        bad = dict(self.interest, experience=[{"id": "example.note", "revision": 2}])
        with self.assertRaises(ValueError):
            ad.append_revision(self.data, self.ident, bad, self.memory)
        changed = copy.deepcopy(self.memory)
        changed["notes"][0]["revisions"].append(dict(
            changed["notes"][0]["revisions"][0], meaning="Reinterpreted"))
        self.assertEqual(ad.validate(self.data, changed), self.data)

    def test_history_cannot_be_silently_overwritten(self):
        bad = copy.deepcopy(self.data)
        bad["entries"][0]["revisions"][0]["reason"] = "Retroactive"
        with self.assertRaises(ValueError):
            ad.verify_transition(self.data, bad, self.memory)
        with self.assertRaises(ValueError):
            ad.verify_transition(self.data, {"schema": ad.SCHEMA, "entries": []}, self.memory)

    def test_restore_across_fresh_read_and_scope(self):
        chosen = dict(self.interest, state="chosen", aim="Examine", continuation="Read")
        data = ad.append_revision(self.data, self.ident, chosen, self.memory)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ad.RELATIVE_PATH
            path.parent.mkdir(parents=True)
            path.with_name("EXPERIENCE.json").write_text(json.dumps(self.memory), encoding="utf-8")
            path.write_text(json.dumps(data), encoding="utf-8")
            restored = ad.load(path)
            self.assertEqual(ad.current(restored, self.memory, scope="writing")[0]["aim"], "Examine")
            self.assertEqual(ad.current(restored, self.memory, scope="research"), [])
            text = ad.context(temp)
            self.assertIn("Examine", text)
            self.assertIn("npr-author-direction/1", text)
            self.assertNotIn('"revisions"', text)
            path.unlink()
            self.assertIn("не восстановлена", ad.context(temp))

    def test_projection_is_read_only(self):
        before = copy.deepcopy(self.data)
        row = ad.current(self.data, self.memory)[0]
        row["experience"].clear()
        ad.recall(self.data, self.ident, self.memory)["revisions"].clear()
        self.assertEqual(self.data, before)

    def test_grounds_distinguish_historical_and_current_meaning(self):
        changed = copy.deepcopy(self.memory)
        changed["notes"][0]["revisions"].append(dict(
            changed["notes"][0]["revisions"][0], meaning="Reinterpreted"))
        chosen = dict(self.interest, state="chosen", aim="Examine",
                      experience=[{"id": "example.note", "revision": 2}])
        data = ad.append_revision(self.data, self.ident, chosen, changed)
        old = ad.grounds(data, self.ident, changed, revision=1)
        self.assertEqual(old["revision"], 1)
        self.assertEqual(old["current_revision"], 2)
        link = old["experience"][0]
        self.assertEqual(link["basis_revision"], 1)
        self.assertEqual(link["basis"]["meaning"], "Meaning")
        self.assertEqual(link["current"]["meaning"], "Reinterpreted")
        self.assertTrue(link["reconsidered"])
        now = ad.grounds(data, self.ident, changed)["experience"][0]
        self.assertFalse(now["reconsidered"])
        now["basis"]["meaning"] = "mutated"
        self.assertEqual(changed["notes"][0]["revisions"][1]["meaning"], "Reinterpreted")
        for bad in (0, 3, True):
            with self.assertRaises(ValueError):
                ad.grounds(data, self.ident, changed, revision=bad)

    def test_game_projection_excludes_other_scopes_without_erasing_them(self):
        data = copy.deepcopy(self.data)
        research = dict(self.interest, state="chosen", aim="Unrelated research",
                        continuation="Outside the game")
        data["entries"].append({"id": "research.example", "scope": "research",
                                "title": "Research", "revisions": [research]})
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ad.RELATIVE_PATH
            path.parent.mkdir(parents=True)
            path.with_name("EXPERIENCE.json").write_text(json.dumps(self.memory), encoding="utf-8")
            path.write_text(json.dumps(data), encoding="utf-8")
            before = path.read_bytes()
            self.assertIn("example.direction", ad.context(temp))
            self.assertNotIn("research.example", ad.context(temp))
            self.assertNotIn("Unrelated research", ad.context(temp))
            self.assertIn("Unrelated research", ad.context(temp, scope="research"))
            self.assertIn("Unrelated research", ad.context(temp, scope=None))
            self.assertEqual(path.read_bytes(), before)

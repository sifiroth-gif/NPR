"""Integration and replay boundaries; no tests prescribe literary decisions."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpg_engine import author_context as ac, author_experience as ae
from rpg_engine import author_direction as ad, author_affect as af


def source(turn=None):
    path = (f"archive/turns/{turn.split('.')[0]}/{turn}.md" if turn else
            "docs/example.md")
    return {"commit": "a" * 40, "path": path, "blob": "b" * 40}


def note(ident, words, turn=None):
    return {"id": ident, "title": ident, "observation": words,
            "sources": [source(turn)], "revisions": [
                {"date": "2026-12-29", "status": "working", "meaning": words,
                 "limits": "Example only", "related": [], "sources": []}]}


class AuthorContextTests(unittest.TestCase):
    def setUp(self):
        self.cursor = "s53.text.043"
        self.memory = {"schema": ae.SCHEMA, "notes": [
            note("water", "Нахар течение цепь", "s53.text.014"),
            note("carry", "Иной взгляд", "s53.text.014"),
            note("future", "Нахар течение цепь", "s53.text.044"),
            note("background", "Background"),
        ]}
        def aim(ident, scope, link):
            return {"id": ident, "title": ident, "scope": scope, "revisions": [
                {"date": "2026-12-29", "state": "interest", "motive": ident,
                 "aim": None, "reason": "Example", "continuation": None,
                 "result": None, "experience": [{"id": link, "revision": 1}],
                 "sources": []}]}
        self.aims = {"schema": ad.SCHEMA, "entries": [
            aim("writing.water", "writing", "water"),
            aim("writing.future", "writing", "future"),
            aim("research.secret", "research", "water")]}
        self.affect = {"schema": af.SCHEMA, "entries": [
            {"note": "water", "scope": "writing", "kind": "relationship",
             "phase": "present", "cues": ["water"]},
            {"note": "carry", "scope": "writing", "kind": "carryover",
             "phase": "present", "cues": []},
            {"note": "background", "scope": "writing", "kind": "background",
             "phase": "present", "cues": []}]}

    def fixture(self, root):
        folder = Path(root) / "campaigns/shiki/author"
        folder.mkdir(parents=True)
        for name, obj in (("EXPERIENCE", self.memory), ("DIRECTION", self.aims),
                          ("AFFECT", self.affect)):
            (folder / (name + ".json")).write_text(json.dumps(obj), encoding="utf-8")
        return folder

    def test_one_snapshot_shared_projection_and_no_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.fixture(root)
            before = {p.name: p.read_bytes() for p in folder.iterdir()}
            with patch.object(ae, "load", wraps=ae.load) as read:
                result = ac.for_scene(root, cursor=self.cursor,
                                      scene={"setting": "Нахар течение цепь"})
            read.assert_called_once()
            self.assertEqual(result["schema"], ac.SCHEMA)
            self.assertEqual([x["id"] for x in result["direction"]], ["writing.water"])
            self.assertEqual([x["id"] for x in result["focus"]], ["water"])
            self.assertEqual(result["affect"]["relationship"][0]["id"], "water")
            self.assertEqual(set(result["notes"]), {"water", "carry", "background"})
            self.assertEqual(result["notes"]["water"]["revision"], 1)
            self.assertNotIn("research.secret", json.dumps(result))
            result["notes"]["water"]["current"]["meaning"] = "Changed locally"
            self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_fresh_load_and_change_of_object(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.fixture(root)
            first = ac.for_scene(root, cursor=self.cursor,
                                 scene={"setting": "Нахар течение цепь"})
            note0 = self.memory["notes"][1]
            new = ae.append_revision(self.memory, "carry", dict(
                note0["revisions"][-1], meaning="Reconsidered"))
            (folder / "EXPERIENCE.json").write_text(json.dumps(new), encoding="utf-8")
            second = ac.for_scene(root, cursor=self.cursor, scene={"place": "Elsewhere"})
            self.assertEqual(first["notes"]["carry"]["revision"], 1)
            self.assertEqual(second["notes"]["carry"]["revision"], 2)
            self.assertEqual(second["notes"]["carry"]["current"]["meaning"], "Reconsidered")
            self.assertEqual(second["affect"]["relationship"], [])
            self.assertEqual(second["focus"], [])

    def test_partial_unavailability_not_empty_memory(self):
        with tempfile.TemporaryDirectory() as root:
            folder = self.fixture(root)
            (folder / "DIRECTION.json").write_text("{", encoding="utf-8")
            result = ac.for_scene(root, cursor=self.cursor,
                                  scene={"setting": "Нахар течение цепь"})
            self.assertEqual(result["unavailable"], ["direction"])
            self.assertEqual(result["focus"][0]["id"], "water")
            self.assertEqual(result["affect"]["relationship"][0]["id"], "water")
            (folder / "EXPERIENCE.json").unlink()
            result = ac.for_scene(root, cursor=self.cursor, scene={})
            self.assertEqual(result["unavailable"], ["experience", "direction", "affect"])

    def test_prior_revision_source_not_silently_lost(self):
        memory = copy.deepcopy(self.memory)
        base = memory["notes"][0]
        base["revisions"][0]["sources"] = [source("s53.text.044")]
        memory = ae.append_revision(memory, "water", dict(
            base["revisions"][0], sources=[], meaning="New reading"))
        state = {"memory": memory, "direction": self.aims,
                 "affect": self.affect, "unavailable": []}
        result = ac.project(state, cursor=self.cursor, query="Нахар течение цепь")
        self.assertEqual(result["focus"], [])
        self.assertEqual(result["affect"]["relationship"], [])
        self.assertEqual(result["direction"], [])

    def test_real_state_restores_at_current_reference_cursor(self):
        state = ac.load()
        self.assertEqual(state["unavailable"], [])
        # Only integrity and internal linkage, not particular interests.
        result = ac.project(state, cursor="s53.text.045")
        for group in result["affect"].values():
            for item in group:
                self.assertIn(item["id"], result["notes"])
        self.assertEqual(result["schema"], ac.SCHEMA)

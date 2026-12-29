"""Check perspective continuity and provenance, not human-like affect."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import author_affect as af, author_experience as ae


def note(ident, *, turn=None, status="working"):
    path = f"archive/turns/{turn.split('.')[0]}/{turn}.md" if turn else "docs/example.md"
    return {"id": ident, "title": ident, "observation": "Observed",
            "sources": [{"commit": "a" * 40, "path": path, "blob": "b" * 40}],
            "revisions": [{"date": "2026-12-29", "status": status, "meaning": "Meaning " + ident,
                           "limits": "Example only", "sources": [], "related": []}]}


class AuthorAffectTests(unittest.TestCase):
    def setUp(self):
        self.cursor = "s53.text.043"
        self.memory = {"schema": ae.SCHEMA, "notes": [
            note("background"), note("carry", turn="s53.text.014"),
            note("relation", turn="s53.text.013"), note("cue", turn="s53.text.014"),
            note("research"), note("future", turn="s53.text.044"),
            note("withdrawn", status="withdrawn")
        ]}
        def entry(ident, kind, scope="writing", phase="present", cues=()):
            return {"note": ident, "kind": kind, "scope": scope, "phase": phase,
                    "cues": list(cues)}
        self.data = {"schema": af.SCHEMA, "entries": [
            entry("background", "background"), entry("carry", "carryover"),
            entry("relation", "relationship", cues=["cue"]),
            entry("research", "background", scope="research"),
            entry("future", "carryover"), entry("withdrawn", "carryover")
        ]}

    def projection(self, **kwargs):
        return af.project(self.data, self.memory, cursor=self.cursor, **kwargs)

    def test_real_state_valid(self):
        memory = ae.load()
        self.assertEqual(af.validate(af.load(memory=memory), memory),
                         af.load(memory=memory))

    def test_object_change_preserves_background_and_carryover(self):
        first = self.projection(cues=["cue"])
        second = self.projection(cues=[])
        self.assertEqual(first["background"], second["background"])
        self.assertEqual(first["carryover"], second["carryover"])
        self.assertEqual([x["id"] for x in second["background"]], ["background"])
        self.assertEqual([x["id"] for x in second["carryover"]], ["carry"])
        self.assertEqual([x["id"] for x in first["relationship"]], ["relation"])
        self.assertEqual(second["relationship"], [])
        self.assertEqual(self.projection(cues=["relation"])["relationship"][0]["id"],
                         "relation")

    def test_scope_and_cursor_boundary(self):
        self.assertEqual([x["id"] for x in self.projection(scope="research")["background"]],
                         ["research"])
        early = af.project(self.data, self.memory, cursor="s53.text.012", cues=["cue"])
        self.assertEqual(early["carryover"], [])
        self.assertEqual(early["relationship"], [])

    def test_meaning_revisable_and_settled_not_erased(self):
        before = copy.deepcopy(self.memory)
        rev = dict(self.memory["notes"][1]["revisions"][-1], meaning="Changed perspective")
        changed = ae.append_revision(self.memory, "carry", rev)
        current = af.project(self.data, changed, cursor=self.cursor)
        self.assertEqual(current["carryover"][0]["current"]["meaning"], "Changed perspective")
        self.assertEqual(current["carryover"][0]["revision"], 2)
        settled = copy.deepcopy(self.data)
        settled["entries"][1]["phase"] = "settled"
        self.assertEqual(af.project(settled, changed, cursor=self.cursor)["carryover"], [])
        self.assertEqual(len(ae.recall(changed, "carry")["note"]["revisions"]), 2)
        self.assertEqual(before, self.memory)
        withdrawn = ae.append_revision(changed, "carry", dict(rev, status="withdrawn"))
        self.assertEqual(af.project(self.data, withdrawn, cursor=self.cursor)["carryover"], [])

    def test_source_on_new_revision_respects_cursor(self):
        rev = dict(self.memory["notes"][1]["revisions"][-1],
                   sources=self.memory["notes"][5]["sources"])
        changed = ae.append_revision(self.memory, "carry", rev)
        self.assertEqual(af.project(self.data, changed, cursor=self.cursor)["carryover"], [])

    def test_invalid_reference_and_mutation(self):
        invalid = copy.deepcopy(self.data)
        invalid["entries"][2]["cues"] = ["missing"]
        with self.assertRaises(ValueError):
            af.validate(invalid, self.memory)
        before = copy.deepcopy(self.memory)
        result = self.projection(cues=["cue"])
        result["relationship"][0]["sources"].clear()
        result["carryover"][0]["current"]["meaning"] = "mutated"
        self.assertEqual(before, self.memory)

    def test_writer_projection_uses_focus_not_periphery(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / af.RELATIVE_PATH
            path.parent.mkdir(parents=True)
            path.with_name("EXPERIENCE.json").write_text(json.dumps(self.memory), encoding="utf-8")
            path.write_text(json.dumps(self.data), encoding="utf-8")
            result = af.for_scene(temp, cursor=self.cursor,
                                  associations={"focus": [], "peripheral": [{"id": "cue"}]})
            self.assertEqual(result["relationship"], [])
            self.assertEqual(result["carryover"][0]["id"], "carry")
            result = af.for_scene(temp, cursor=self.cursor, associations={"focus": [{"id": "cue"}]})
            self.assertEqual(result["relationship"][0]["id"], "relation")
            path.unlink()
            self.assertIsNone(af.for_scene(temp, cursor=self.cursor))

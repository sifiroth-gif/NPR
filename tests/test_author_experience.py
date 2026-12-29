"""Test persistence semantics, not artistic or psychological merit."""
import copy
import hashlib
import unittest

from rpg_engine import author_experience as ae


class AuthorExperienceTests(unittest.TestCase):
    def setUp(self):
        # The author's real interests and current links are allowed to change.
        # Test the persistence contract against synthetic notes, not the
        # author's evolving self-description.
        self.id = "example.first"
        source = {"commit": "a" * 40, "path": "archive/example.md", "blob": "b" * 40}
        def revision(meaning, related):
            return {"date": "2026-12-29", "status": "working",
                    "meaning": meaning, "limits": "Example only",
                    "sources": [], "related": related}
        def note(ident, revisions):
            return {"id": ident, "title": ident, "observation": "Example observation",
                    "sources": [dict(source)], "revisions": revisions}
        self.data = {"schema": ae.SCHEMA, "notes": [
            note(self.id, [revision("Earlier meaning", []),
                           revision("Present meaning", ["example.second"])]),
            note("example.second", [revision("Related meaning", [])]),
        ]}

    def test_real_memory_is_valid(self):
        data = ae.load()
        self.assertEqual(ae.validate(data), data)

    def test_seed_and_recall(self):
        result = ae.recall(self.data, self.id)
        self.assertEqual(len(result["note"]["revisions"]), 2)
        self.assertEqual(result["note"]["id"], self.id)
        self.assertIn("example.second", [n["id"] for n in result["related"]])
        self.assertEqual(len(ae.index(self.data)), len(self.data["notes"]))

    def test_links_can_change_without_erasing_earlier_meaning(self):
        original = ae.recall(self.data, self.id)["note"]
        revision = dict(original["revisions"][-1], related=[])
        updated = ae.append_revision(self.data, self.id, revision)
        result = ae.recall(updated, self.id)
        self.assertEqual(result["related"], [])
        self.assertEqual(result["note"]["revisions"][:-1], original["revisions"])
        self.assertEqual(result["note"]["revisions"][-1]["related"], [])

    def test_new_meaning_keeps_old_observation_and_history(self):
        original = copy.deepcopy(self.data)
        old = ae.recall(original, self.id)["note"]
        rev = dict(old["revisions"][-1], meaning="Новая интерпретация", status="withdrawn")
        updated = ae.append_revision(self.data, self.id, rev)
        current = ae.recall(updated, self.id)["note"]
        self.assertEqual(self.data, original)
        self.assertEqual(current["sources"], old["sources"])
        self.assertEqual(current["observation"], old["observation"])
        self.assertEqual(current["revisions"][:-1], old["revisions"])
        self.assertEqual(current["revisions"][-1]["status"], "withdrawn")
        self.assertEqual(ae.verify_transition(original, updated), updated)
        self.assertEqual(next(n for n in ae.index(updated) if n["id"] == self.id)["current"], rev)

    def test_recall_returns_copies(self):
        before = copy.deepcopy(self.data)
        result = ae.recall(self.data, self.id)
        result["note"]["sources"].clear()
        result["related"][0]["current"]["meaning"] = "changed"
        self.assertEqual(self.data, before)

    def test_rewrite_of_observation_or_old_meaning_rejected(self):
        for field in ("observation", "meaning"):
            changed = copy.deepcopy(self.data)
            n = next(n for n in changed["notes"] if n["id"] == self.id)
            if field == "meaning":
                n["revisions"][0][field] = "rewritten"
            else:
                n[field] = "rewritten"
            with self.assertRaises(ValueError):
                ae.verify_transition(self.data, changed)

    def test_removal_of_unlinked_note_rejected(self):
        a = copy.deepcopy(self.data)
        for n in a["notes"]:
            for rev in n["revisions"]:
                rev["related"] = []
        b = copy.deepcopy(a)
        b["notes"].pop()
        with self.assertRaises(ValueError):
            ae.verify_transition(a, b)

    def test_unknown_link_and_unpinned_source_rejected(self):
        for bad in ("link", "source"):
            changed = copy.deepcopy(self.data)
            n = changed["notes"][0]
            if bad == "link":
                n["revisions"][-1]["related"].append("missing")
            else:
                n["sources"][0]["commit"] = "game-state/shiki"
            with self.assertRaises(ValueError):
                ae.validate(changed)

    def test_git_blob_integrity(self):
        raw = "Текст источника\n".encode()
        digest = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        source = {"commit": "a" * 40, "path": "archive/example.md", "blob": digest}
        self.assertTrue(ae.source_matches(source, raw))
        self.assertFalse(ae.source_matches(source, raw + b" "))

    def test_compare_keeps_order_history_sources_and_limits(self):
        before = copy.deepcopy(self.data)
        ids = ["example.second", self.id]
        result = ae.compare(self.data, ids)
        self.assertEqual([x["id"] for x in result["cases"]], ids)
        note = result["cases"][1]
        self.assertEqual(note["current_revision"], 2)
        self.assertEqual(note["observation"], self.data["notes"][0]["observation"])
        self.assertEqual(note["sources"], self.data["notes"][0]["sources"])
        self.assertEqual(note["revisions"], self.data["notes"][0]["revisions"])
        note["revisions"][0]["limits"] = "changed"
        note["sources"].clear()
        self.assertEqual(self.data, before)

    def test_compare_exposes_withdrawn_reading_without_rewriting_history(self):
        old = self.data["notes"][0]["revisions"][-1]
        revised = ae.append_revision(self.data, self.id,
                                     dict(old, status="withdrawn"),)
        note = ae.compare(revised, [self.id, "example.second"])["cases"][0]
        self.assertEqual(note["revisions"][-1]["status"], "withdrawn")
        self.assertEqual(note["revisions"][:-1], self.data["notes"][0]["revisions"])

    def test_compare_requires_distinct_existing_experiences(self):
        for bad in ([], [self.id], [self.id, self.id]):
            with self.assertRaises(ValueError):
                ae.compare(self.data, bad)
        with self.assertRaises(KeyError):
            ae.compare(self.data, [self.id, "missing"])

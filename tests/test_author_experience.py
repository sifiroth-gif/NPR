"""Test persistence semantics, not artistic or psychological merit."""
import copy
import hashlib
import unittest

from rpg_engine import author_experience as ae


class AuthorExperienceTests(unittest.TestCase):
    def setUp(self):
        self.data = ae.load()
        self.id = "nahar.perception"

    def test_seed_and_recall(self):
        result = ae.recall(self.data, self.id)
        self.assertGreaterEqual(len(result["note"]["revisions"]), 2)
        self.assertEqual(result["note"]["id"], self.id)
        self.assertIn("ordinary.independent_life", [n["id"] for n in result["related"]])
        self.assertEqual(len(ae.index(self.data)), len(self.data["notes"]))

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

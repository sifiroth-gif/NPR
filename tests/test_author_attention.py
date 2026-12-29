"""Check retrieval, boundaries and provenance, not literary quality."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import author_attention as aa, author_experience as ae, author_direction as ad


def note(ident, words, turn, related=(), status="working"):
    s = {"commit": "a" * 40, "path": f"archive/turns/{turn.split('.')[0]}/{turn}.md",
         "blob": "b" * 40}
    return {"id": ident, "title": ident, "observation": words, "sources": [s],
            "revisions": [{"date": "2026-12-29", "status": status, "meaning": words,
                           "limits": "Example only", "sources": [], "related": list(related)}]}


class AttentionTests(unittest.TestCase):
    def setUp(self):
        self.cursor = "s53.text.043"
        self.memory = {"schema": ae.SCHEMA, "notes": [
            note("water", "Нахар течение цепь", "s53.text.014", ["sun"]),
            note("sun", "Солнце подоконник ощущение", "s53.text.042"),
            note("engineer", "Ивата чертёж нивелир", "s53.text.032"),
            note("future", "Нахар течение цепь", "s53.text.044"),
            note("withdrawn", "Нахар течение цепь", "s53.text.013", status="withdrawn"),
            note("research", "Нахар течение цепь", "s53.text.012")
        ]}
        self.memory["notes"][-1]["sources"][0]["path"] = "docs/research.md"
        self.aims = {"schema": ad.SCHEMA, "entries": [
            {"id": "writing.engineer", "title": "Engineer", "scope": "writing",
             "revisions": [{"date": "2026-12-29", "state": "interest", "motive": "Engineer",
                            "aim": None, "reason": "Interest", "continuation": None,
                            "result": None, "experience": [{"id": "engineer", "revision": 1}],
                            "sources": []}]}
        ]}

    def query(self, q, **kwargs):
        return aa.search(self.memory, self.aims, q, cursor=self.cursor, **kwargs)

    def test_situation_focus_and_separate_association(self):
        result = self.query("Нахар течение цепь")
        self.assertEqual([x["id"] for x in result["focus"]], ["water"])
        self.assertEqual([x["id"] for x in result["peripheral"]], ["sun"])
        self.assertEqual(result["focus"][0]["sources"], self.memory["notes"][0]["sources"])
        self.assertEqual(result["peripheral"][0]["reasons"][0]["via"], "water")
        self.assertIn("limits", result["focus"][0]["current"])

    def test_no_unrelated_interest_or_empty_query_activation(self):
        for query in ("", "шкипер", "Дальше по игре"):
            self.assertEqual(self.query(query)["focus"], [])
            self.assertEqual(self.query(query)["peripheral"], [])
        result = self.query("Ивата чертёж нивелир")
        self.assertEqual(result["focus"][0]["id"], "engineer")
        self.assertIn("current_direction", [x["channel"] for x in result["focus"][0]["reasons"]])

    def test_exact_anchor_and_future_excluded(self):
        result = self.query("", anchors=["s53.text.014", "s53.text.044"])
        self.assertEqual([x["id"] for x in result["focus"]], ["water"])
        self.assertEqual(result["focus"][0]["reasons"][0]["channel"], "source")

    def test_current_meaning_used_not_old_revision(self):
        revised = copy.deepcopy(self.memory)
        n = revised["notes"][2]
        n["revisions"][0]["meaning"] = "Забытые башни"
        n["revisions"].append(dict(n["revisions"][0], meaning="Новый смысл"))
        result = aa.search(revised, self.aims, "Забытые башни", cursor=self.cursor)
        self.assertEqual(result["focus"], [])
        result = aa.search(revised, self.aims, "Новый смысл", cursor=self.cursor)
        self.assertEqual(result["focus"][0]["revision"], 2)

    def test_semantic_channel_and_failure_fallback(self):
        def enc(texts):
            return [[1., 0.] if text.startswith("query: ") or "Нахар течение цепь" in text
                    else [0., 1.] for text in texts]
        result = self.query("отдельное восприятие", enc=enc)
        self.assertEqual(result["semantic"], "available")
        self.assertEqual(result["focus"][0]["id"], "water")
        self.assertIn("semantic_candidate", [r["channel"] for r in result["focus"][0]["reasons"]])
        def bad(_):
            raise RuntimeError("offline model unavailable")
        result = self.query("Нахар течение цепь", enc=bad)
        self.assertEqual(result["semantic"], "unavailable")
        self.assertEqual(result["focus"][0]["id"], "water")

    def test_scene_transition_and_read_only(self):
        before = copy.deepcopy(self.memory)
        result = self.query("Нахар течение цепь")
        result["focus"][0]["sources"].clear()
        self.assertEqual(self.memory, before)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ad.RELATIVE_PATH
            path.parent.mkdir(parents=True)
            path.with_name("EXPERIENCE.json").write_text(json.dumps(self.memory), encoding="utf-8")
            path.write_text(json.dumps(self.aims), encoding="utf-8")
            scene = {"preceding_scene": {"turn": "s53.text.014", "text": "Нахар течение цепь",
                                         "relation": "transition"}}
            self.assertIsNone(aa.for_scene(temp, cursor=self.cursor, scene=scene, player="", people={}))
            scene["preceding_scene"]["relation"] = "same_scene"
            result = aa.for_scene(temp, cursor=self.cursor, scene=scene, player="", people={})
            self.assertEqual(result["focus"][0]["id"], "water")
            path.unlink()
            self.assertIsNone(aa.for_scene(temp, cursor=self.cursor, scene=scene, player="", people={}))

    def test_real_corpus(self):
        memory = ae.load()
        aims = ad.load(memory=memory)
        # Exact source retrieval should find a source-grounded current note.
        # Do not freeze any actual author's interests or meanings.
        eligible = aa._documents(memory, "s53.text.045")
        if eligible:
            ident, (_, turns, _) = next(iter(eligible.items()))
            result = aa.search(memory, aims, "", cursor="s53.text.045", anchors=[turns[0]], limit=20)
            self.assertIn(ident, [x["id"] for x in result["focus"]])

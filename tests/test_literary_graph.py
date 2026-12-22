"""Off-game regression tests. No invented production vectors or text fixtures from books."""
from contextlib import closing
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from rpg_engine import literary_atlas as a, literary_graph as graph, literary_gm, meaning, writer_context
from rpg_engine.episode import Episode


class Navigation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = a.open_db(self.root / "library.sqlite")
        self.addCleanup(self.db.close)
        self.path = self.root / "atlas.json"
        # Use a second fiction source registered only in the manifest, plus a PDF stand-in.
        self.data = {"schema": "npr-literary-atlas/1", "sources": {},
                     "graph": {"schema": "npr-literary-graph/1", "concepts": {
                         "time": {"label": "Ожидание", "terms": "ожидание"},
                         "voice": {"label": "Голос", "terms": "голос"}},
                         "links": [{"left": "time", "right": "voice", "relation": "contrast",
                                    "examples": ["a", "b"], "study": "c", "reason": "Проверка"}]}}
        for name, body, topic in [("a", "Стучат часы.", "time"),
                                  ("b", "Слышен смех.", "voice"), ("c", "О паузах.", "time")]:
            paper = name == "c"
            path = self.root / ("02-c.pdf" if paper else name+".txt")
            path.write_text(body, encoding="utf-8")
            self.data["sources"][name] = {
                "kind": "science" if paper else "fiction", "sha": a.digest(path.read_bytes()),
                "entries": [{"key": name, "concepts": [topic], "evidence": "checked" if paper else "read",
                             "title": body, "note": body, "pages" if paper else "lines": [1, 1]}]}
        self.write()
        with patch.object(a, "BOOKS", ("a",)), patch.object(a, "PAPERS", ("c",)), \
                patch.object(a.subprocess, "check_output", return_value="О паузах.\f".encode()):
            a.build(self.db, self.root, self.path)

    def write(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")

    def test_graph_works_without_runtime_and_keeps_studies_separate(self):
        out = graph.explore(self.db, "Ожидание", path=self.path)
        self.assertEqual(out["mode"], "lexical")
        self.assertEqual(out["paths"][0]["examples"], ["a", "b"])
        self.assertEqual(out["examples"]["a"]["evidence"], "read")
        self.assertEqual(out["studies"]["c"]["pages"], [1, 1])
        self.assertFalse(out["proposals"])
        self.assertNotIn("c", out["examples"])
        self.assertFalse({"mood", "must", "plot", "outcome"} & out.keys())

    def test_reverse_path_filter_and_manual_scope(self):
        nav = graph.explore(self.db, "Голос", lenses=["voice"], via="contrast", path=self.path)
        self.assertEqual(nav["paths"][0]["examples"], ["b", "a"])
        a.pin(self.db, "one", [nav["examples"]["b"]["id"]])
        out = graph.explore(self.db, "Ожидание", path=self.path, via="analogy", scope="one")
        self.assertFalse(out["paths"])
        self.assertEqual(out["active"]["results"][0]["text"], "Слышен смех.")
        self.assertFalse(a.active(self.db, "two")["results"])

    def test_changed_edition_or_wrong_evidence_is_not_reused(self):
        self.data["sources"]["a"]["entries"][0]["note"] = "Другой текст."
        self.write()
        with self.assertRaisesRegex(ValueError, "stale"):
            graph.catalog(self.db, self.path)
        self.data["sources"]["a"]["sha"] = "f"*64
        self.write()
        with self.assertRaisesRegex(ValueError, "edition"):
            graph.catalog(self.db, self.path)

    def test_incomplete_index_cannot_be_certified(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            a.verify(self.db, meaning.MODEL_ID)

    def test_explicit_lexical_mode_keeps_the_model_off(self):
        argv = ["reader.py", "--db", str(self.root / "library.sqlite"), "search", "часы", "--lexical"]
        with patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=io.StringIO) as stream, \
                patch.object(meaning, "encoder", side_effect=AssertionError("unexpected E5")):
            a.main()
            report = json.loads(stream.getvalue())
        self.assertEqual(report["mode"], "lexical")
        self.assertFalse(report["semantic_channels"])
        self.assertEqual(report["results"][0]["source"], "a")

    def test_published_references_only_across_move(self):
        def row(i, place, kind="play"):
            return {"id": f"s54.text.00{i}", "kind": kind, "place": place,
                    "gm": "**Среда, 12 мая 1305 года**\n\n*Порт*\n\nСмотритель чинит фонарь.\n\n**Ход Шики.**",
                    "player": "private"}
        before = [row(1, "Порт"), row(2, "Порт", "ooc"), row(3, "Порт", "void"),
                  dict(row(4, "Порт"), gm="Смотритель чинит фонарь."), row(6, "Дом")]
        (self.root/"archive").mkdir()
        (self.root/"archive/session-054-turns.jsonl").write_text(
            "\n".join(map(json.dumps, before)), encoding="utf-8")
        current = row(5, "Дом")
        key = current["id"]
        packet = {"cursor": key, "next_id": row(6, "Дом")["id"]}
        e = Episode(self.root, packet, {key: current})
        packet["story"] = literary_gm.compose({"cursor": {"id": key}}, packet, e)
        self.assertEqual(packet["story"]["across_place"], [[before[0]["id"], key]])
        packet["scene_context"] = {"as_of": key, "episode_sources": [
            {"id": key}, {"id": row(6, "Дом")["id"]}], "shiki": "private"}
        packet["story"]["threads"] = [{"turn": before[0]["id"], "via": "background"}]
        packet["echo"] = {"from": key, "what": "private"}
        packet["hides"] = "private"
        original = copy.deepcopy(packet)
        nav = graph.explore(self.db, "Ожидание", path=self.path, packet=packet)
        refs = nav["memory_sources"]
        self.assertEqual(refs, {"cursor": [key], "episode": [key], "across_place": [before[0]["id"], key]})
        self.assertNotIn("private", str(nav))
        self.assertEqual(original, packet)
        for bad in [{"lag": {"recorded_turn": "s54.text.004"}}, {"state_errors": ["gap"]},
                    {"fold_errors": ["gap"]}, {"lag_status": {"write_allowed": False}}]:
            self.assertFalse(writer_context.reading_sources({**packet, **bad}))

    def test_source_links_in_public_manifest(self):
        data = json.loads(graph.DEFAULT.read_text(encoding="utf-8"))
        entries = {item["key"]: item for book in data["sources"].values() for item in book["entries"]
                   if item.get("key")}
        for link in data["graph"]["links"]:
            self.assertIn("pages", entries[link["study"]])
            for side, key in zip(("left", "right"), link["examples"], strict=True):
                self.assertIn(link[side], entries[key]["concepts"])
                self.assertIn("lines", entries[key])


@unittest.skipUnless(os.getenv("NPR_TEST_ATLAS_DB"), "optional private E5 release test")
class PrivateRelease(unittest.TestCase):
    def test_real_overflow_and_projection_integrity(self):
        import struct

        source = Path(os.environ["NPR_TEST_ATLAS_DB"]).resolve()
        with tempfile.TemporaryDirectory() as tmp, closing(a.open_db(Path(tmp)/"test.sqlite")) as db:
            with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as src:
                src.backup(db)
            enc = meaning.encoder()
            model = meaning.MODEL_ID
            # Only on a throwaway copy: emulate an old encoder's truncated input.
            rows = db.execute("SELECT id,body FROM words WHERE length(body)>1000 ORDER BY id")
            ident, body = next((i, t) for i, t in rows if enc.tok.encode("passage: " + t).overflowing)
            truncated = struct.pack("<384f", *enc(["passage: " + body])[0])
            original = db.execute("SELECT vec FROM vectors WHERE id=?", (ident,)).fetchone()[0]
            self.assertNotEqual(truncated, original)
            db.execute("UPDATE vectors SET vec=? WHERE id=?", (truncated, ident))
            self.assertEqual(a.recheck_long(db, enc, model)["changed"], 1)
            restored = db.execute("SELECT vec FROM vectors WHERE id=?", (ident,)).fetchone()[0]
            self.assertLess(max(abs(x-y) for x,y in zip(struct.unpack("<384f", original),
                                                          struct.unpack("<384f", restored))), 1e-5)
            self.assertEqual(a.recheck_long(db, enc, model)["changed"], 0)
            db.execute("DELETE FROM literary_neighbors WHERE passage=(SELECT min(passage) FROM literary_neighbors)")
            self.assertEqual(graph._projection(db, model), "stale")
            result = graph.link(db, model)
            self.assertEqual(result["proposed"], 2 * result["passages"])
            self.assertEqual(graph._projection(db, model), "available")

    def test_real_model_integrity_and_invalidated_projection(self):
        source = Path(os.environ["NPR_TEST_ATLAS_DB"]).resolve()
        with tempfile.TemporaryDirectory() as tmp, closing(a.open_db(Path(tmp)/"test.sqlite")) as db:
            with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as src:
                src.backup(db)
            enc = meaning.encoder()
            self.assertIsNotNone(enc)
            model = meaning.MODEL_ID
            a.verify(db, model)
            out = graph.explore(db, "радость открытия", enc, model)
            self.assertEqual(out["mode"], "hybrid")
            self.assertEqual(out["neighbors"], "available")
            self.assertTrue(out["paths"] and out["similar_notes"] and out["proposals"])
            self.assertTrue(all(x["evidence"] == "proposed" for x in out["proposals"]))
            self.assertEqual(a.vectorize(db, enc, model)["encoded"], 0)
            db.execute("DELETE FROM vectors WHERE id=?", (out["originals"][0]["id"],))
            self.assertEqual(graph._projection(db, model), "stale")
            self.assertEqual(a.vectorize(db, enc, model)["encoded"], 1)
            db.execute("UPDATE vectors SET vec=x'01' WHERE id=?", (out["originals"][0]["id"],))
            with self.assertRaisesRegex(ValueError, "dimension"):
                a.verify(db, model)

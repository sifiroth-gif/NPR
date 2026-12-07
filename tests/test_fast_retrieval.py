"""Fast retrieval must not promote hidden facts, expired facts or missing routes."""
import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import entity_memory, limits, nextpack, recall_request


class FastRetrievalTests(unittest.TestCase):
    def test_private_budget(self):
        self.assertEqual(limits.GM_ONLY_NORM, 4_000_000)
        self.assertEqual(limits.NEXT_HARD, 84_500)

    def test_scene_entities_are_public_active_and_not_duplicate_roster(self):
        def fact(key, visibility="player_known", **kw):
            return dict(id=key, field=key, value=key, source="s34.text.108",
                        visibility=visibility, **kw)
        card = {"label": "Пробирка", "aliases": ["пробирку"], "facts": [
            fact("holder"), fact("secret", "gm_only"), fact("old", superseded_by="holder"),
            fact("expired", valid_until="0023-04-02T15:00:00")]}
        ledger = {"entities": {"sample": card, "npc": dict(card)}}
        result = entity_memory.scene_view(ledger, scene={"present": ["npc"]},
            cursor={"at": "0023-04-02T15:35:23"}, action="осматриваю пробирку",
            exclude=["npc"])
        self.assertEqual([x["id"] for x in result["items"]], ["sample"])
        self.assertEqual([f["id"] for f in result["items"][0]["facts"]], ["holder"])

    def test_routes_use_existing_files_and_dedupe(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / "archive/turns/s34/s34.text.108.md"
            p.parent.mkdir(parents=True)
            p.write_text("source", encoding="utf-8")
            (root / "archive/session-033-turns.jsonl").write_text("", encoding="utf-8")
            pack = {"cursor": "s34.text.108", "present": {
                "npc": {"past": ["s33.text.067 — сказал", "s99.text.001 — сказал",
                                 "s34.text.108 — сказал"]}}}
            nextpack._attach_source_routes(root, pack)
            self.assertEqual(pack["source_routes"]["turns"], {
                "s34.text.108": "archive/turns/s34/s34.text.108.md",
                "s33.text.067": "archive/session-033-turns.jsonl#s33.text.067"})

    def test_no_optional_routes_over_target(self):
        pack = {"cursor": "s34.text.108", "large": "x" * limits.NEXT_TARGET}
        nextpack._attach_source_routes(".", pack)
        self.assertNotIn("source_routes", pack)

    def test_recall_keeps_source_and_line_range(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            p = root / recall_request.ANSWER
            p.parent.mkdir()
            p.write_text(json.dumps({"cursor": "s34.text.108", "answers": [
                {"q": "test", "hits": [{"id": "s33.text.067", "at": "", "how": "слова",
                  "what": "test", "source": "archive/session-033-turns.jsonl", "lines": [67, 67]}]}]}),
                encoding="utf-8")
            view = recall_request.view(root, {"cursor": {"id": "s34.text.108"}})
            hit = view["answers"][0]["top"][0]
            self.assertEqual(hit["source"], "archive/session-033-turns.jsonl")
            self.assertEqual(hit["lines"], [67, 67])

    def test_build_reuses_supplied_indexes(self):
        from unittest.mock import patch
        from rpg_engine import live_scene
        with tempfile.TemporaryDirectory() as d:
            ledger, index = {"entities": {}}, {"entities": {}}
            with patch.object(live_scene.entity_memory, "load", side_effect=AssertionError("reloaded")), \
                 patch.object(live_scene.general_memory, "load", side_effect=AssertionError("reloaded")), \
                 patch.object(live_scene, "build", return_value={}) as build:
                live_scene.build_for_state({}, [], d, entity_ledger=ledger, memory_index=index)
                self.assertIs(build.call_args.kwargs["entity_ledger"], ledger)
                self.assertIs(build.call_args.kwargs["memory_index"], index)

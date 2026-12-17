import json
import tempfile
import unittest
from pathlib import Path

from rpg_engine import inventory, continuity_guard


class InventoryTests(unittest.TestCase):
    def test_seed_exact_cursor_and_no_refill(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / inventory.PATH
            path.parent.mkdir()
            path.write_text(json.dumps({"schema": inventory.SCHEMA, "cursor": "s47.text.032",
                                       "items": {"inv_coat": {"name": "coat", "holder": "shiki", "where": "worn"},
                                                 "inv_bag": {"name": "bag", "holder": "shiki", "where": "worn"},
                                                 "inv_tools": {"name": "tools", "holder": "shiki", "where": "in:inv_bag"}}}))
            hot = {"cursor": {"id": "s47.text.031"}, "shiki": {}, "things": {}}
            self.assertFalse(inventory.initialize(tmp, hot))
            hot["cursor"]["id"] = "s47.text.032"
            self.assertTrue(inventory.initialize(tmp, hot))
            continuity_guard.apply_things(hot, {"things": {"inv_bag": {"was": {"where": "worn"},
                                                  "now": {"where": "home:bench"}}}}, "s47.text.033", "now")
            hot["cursor"]["id"] = "s47.text.033"
            inventory.refresh(hot)
            self.assertFalse(inventory.initialize(tmp, hot))
            self.assertEqual(hot["things"]["inv_tools"]["where"], "in:inv_bag")
            self.assertNotIn("count", hot["things"]["inv_tools"])
            self.assertTrue(inventory.write(tmp, hot))
            self.assertFalse(inventory.write(tmp, hot))
            self.assertEqual(json.loads(path.read_text())["items"]["inv_bag"]["where"], "home:bench")

    def test_persistent_items_survive_operational_pruning(self):
        hot = {"things": {"inv_coat": {"name": "coat", "where": "worn"}}}
        hot["things"].update({str(i): {"name": str(i)} for i in range(65)})
        continuity_guard.apply_things(hot, {"things": {}}, "s47.text.033", "now")
        self.assertIn("inv_coat", hot["things"])
        self.assertEqual(len(hot["things"]), 61)

    def test_confirmed_changes(self):
        with self.assertRaises(ValueError):
            inventory.confirmed({"other": {"now": {"where": "worn"}}})
        self.assertEqual(inventory.confirmed({"inv_coat": {"now": {"where": "worn"}}}),
                         {"inv_coat": {"now": {"where": "worn"}}})

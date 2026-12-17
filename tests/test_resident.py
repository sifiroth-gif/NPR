import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpg_engine import resident


class ResidentTests(unittest.TestCase):
    def test_pending_plain_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(resident.pending(root))
            (root / "NPR_REQUEST.json").write_text(json.dumps({"schema":"npr-chat/2","nonce":"one"}))
            self.assertTrue(resident.pending(root))
            (root / "NPR_RESULT.json").write_text(json.dumps({"nonce":"one","status":"saved"}))
            self.assertFalse(resident.pending(root))
            (root / "NPR_REQUEST.json").write_text(json.dumps({"schema":"npr-chat/2","nonce":"two"}))
            self.assertTrue(resident.pending(root))

    def test_switch_defaults_off(self):
        client = resident.GitHub("dummy")
        with patch.object(client, "get", return_value=({"value":"actions"},None)):
            self.assertFalse(client.enabled())
        with patch.object(client, "get", return_value=({"value":"resident"},None)):
            self.assertTrue(client.enabled())

    def test_ref_etag_retains_head(self):
        client = resident.GitHub("dummy")
        sha = "a" * 40
        with patch.object(client, "get", side_effect=[({"object":{"sha":sha}}, "etag"), (None,"etag")]) as get:
            self.assertEqual(client.chat_head(), sha)
            self.assertEqual(client.chat_head(), sha)
            self.assertEqual(get.call_args.args[1], "etag")

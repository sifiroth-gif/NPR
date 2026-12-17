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

    def test_unchanged_request_uses_no_fetch(self):
        client = resident.GitHub("dummy")
        head = "a" * 40
        with patch.object(client, "chat_head", return_value=head), patch.object(resident, "sync") as sync:
            self.assertEqual(resident.recheck_request(Path("/tmp/chat"), client, head), head)
            sync.assert_not_called()

    def test_changed_request_reloads(self):
        client = resident.GitHub("dummy")
        head = "b" * 40
        with patch.object(client, "chat_head", return_value=head), patch.object(resident, "sync", return_value=head) as sync:
            self.assertEqual(resident.recheck_request(Path("/tmp/chat"), client, "a" * 40), head)
            sync.assert_called_once_with(Path("/tmp/chat"), resident.CHAT, head)

    def test_unchanged_state_checks_dirty_index_without_fetch(self):
        head = "a" * 40
        with patch.object(resident, "check_clone"), patch.object(resident, "git", side_effect=[head, "",]) as git:
            self.assertEqual(resident.sync(Path("/tmp/state"), resident.STATE, head), head)
            self.assertEqual(git.call_count, 2)
        with patch.object(resident, "check_clone"), patch.object(resident, "git", side_effect=[head, "M recovery/TURN.json", ""]) as git:
            self.assertEqual(resident.sync(Path("/tmp/state"), resident.STATE, head), head)
            git.assert_called_with(Path("/tmp/state"), "reset", "--hard", head)

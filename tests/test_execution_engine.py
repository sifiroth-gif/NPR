import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rpg_engine import chat_bridge as bridge, execution_client as transport, overlay

NONCE = "draft-nonce-01"
RESUME = "draft-nonce-02"
SEAL = b"x" * 32
TURN = {"id": "s01.text.002", "gm": "Дословная сцена.", "review": {"predecessor": "s01.text.001"}}
RAW = b'{"id":"s01.text.001"}'
CAPSULE = {"basis": overlay.blob_sha(RAW), "roles": bridge.ROLES, "rehearsal": False}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.chat = self.root / "chat"
        self.chat.mkdir()
        self.ref = "refs/heads/npr/chat"

    def run_command(self, nonce, op, payload, **kwargs):
        request = {"schema": bridge.PLAIN_SCHEMA, "nonce": nonce, "op": op, "payload": payload}
        def send(chat, ref, raw, files):
            for name, value in files.items():
                bridge._write(chat / name, value)
        with patch.object(bridge, "_send", side_effect=send), patch.object(bridge, "_fold_output"):
            return bridge._plain_worker(self.chat, self.state, self.ref, json.dumps(request).encode(), request, SEAL)

    def test_failed_publication_seals_and_resumes_without_writer(self):
        with patch.object(bridge, "execute_dialogue", side_effect=bridge.PublicationDraft(CAPSULE, TURN)):
            first = self.run_command(NONCE, "play", {})
        self.assertTrue(first["recoverable"])
        self.assertEqual(first["gm"], TURN["gm"])
        self.assertNotIn(TURN["gm"], (self.chat / bridge.RECOVERY).read_text())
        recovered = {"status": "saved", "gm": TURN["gm"], "id": TURN["id"]}
        with patch.object(bridge, "_resume_publication", return_value=recovered) as resume, \
                patch.object(bridge, "execute_dialogue", side_effect=AssertionError("writer repeated")):
            second = self.run_command(RESUME, "resume", {"reply_to": NONCE})
        self.assertEqual(second["gm"], first["gm"])
        self.assertEqual(resume.call_args.args[2], {"capsule": CAPSULE, "accepted": TURN})
        self.assertTrue(bridge._read(self.chat / bridge.RECOVERY)["cleared"])

    def test_new_play_cannot_erase_pending_draft(self):
        with patch.object(bridge, "execute_dialogue", side_effect=bridge.PublicationDraft(CAPSULE, TURN)):
            self.run_command(NONCE, "play", {})
        with patch.object(bridge, "execute_dialogue", side_effect=AssertionError("new scene")):
            blocked = self.run_command(RESUME, "play", {})
        self.assertEqual(blocked["blocked_by"], NONCE)
        self.assertEqual(blocked["recovery_nonce"], NONCE)
        self.assertEqual(blocked["gm"], TURN["gm"])

    def test_discard_with_changed_basis_preserves_draft(self):
        with patch.object(bridge, "execute_dialogue", side_effect=bridge.PublicationDraft(CAPSULE, TURN)):
            self.run_command(NONCE, "play", {})
        with patch.object(bridge.gitio, "_turn", return_value=b'{"id":"s01.text.003"}'):
            result = self.run_command(RESUME, "discard_draft", {"reply_to": NONCE})
        self.assertEqual(result["status"], "draft")
        self.assertTrue(result["recoverable"])
        self.assertEqual(result["gm"], TURN["gm"])
        self.assertEqual(bridge._read(self.chat / bridge.RECOVERY)["nonce"], RESUME)

    def test_resume_revalidates_unchanged_basis_only(self):
        model, flow = Mock(), Mock()
        checkpoint = {"capsule": CAPSULE, "accepted": TURN}
        with patch.object(bridge.gitio, "_turn", return_value=RAW), \
                patch("rpg_engine.hot.validate_turn"), patch.object(bridge, "_restore", return_value=flow), \
                patch.object(bridge, "_publish_or_keep_draft", return_value={"status": "saved"}) as save:
            result = bridge._resume_publication(self.state, self.root, checkpoint, model, Mock())
        self.assertEqual(result["status"], "saved")
        flow._check_transition.assert_called_once_with(TURN)
        self.assertEqual(save.call_args.args[3], TURN)
        model.call.assert_not_called()
        with patch.object(bridge.gitio, "_turn", return_value=b'{"id":"s01.text.003"}'), \
                patch.object(bridge, "_restore", side_effect=AssertionError("different predecessor")):
            with self.assertRaises(bridge.gitio.Conflict):
                bridge._resume_publication(self.state, self.root, checkpoint, model, Mock())

    def test_lost_ack_recovers_already_saved(self):
        with patch.object(bridge.gitio, "_turn", return_value=json.dumps(TURN).encode()), \
                patch.object(bridge, "_restore", side_effect=AssertionError("already saved")):
            result = bridge._resume_publication(self.state, self.root, {"capsule": CAPSULE, "accepted": TURN}, Mock(), Mock())
        self.assertEqual(result["gm"], TURN["gm"])
        self.assertEqual(result["status"], "saved")


class ClientTests(unittest.TestCase):
    def test_wait_matches_nonce_not_old_result(self):
        clock = [0.0]
        client = transport.Client("test", clock=lambda: clock[0], sleep=lambda t: clock.__setitem__(0, clock[0]+t))
        with patch.object(client, "_file", side_effect=[
            ({"nonce": NONCE, "status": "saved"}, "a", "sha"), (None, "a", None),
            ({"nonce": RESUME, "status": "saved", "gm": "Scene"}, "b", "sha")]) as read:
            self.assertEqual(client.wait(RESUME, timeout=10, interval=2)["gm"], "Scene")
        self.assertEqual(read.call_args_list[1].kwargs["etag"], "a")

    def test_timeout_does_not_resubmit(self):
        clock = [0.0]
        client = transport.Client("test", clock=lambda: clock[0], sleep=lambda t: clock.__setitem__(0, clock[0]+t))
        with patch.object(client, "_file", return_value=({"nonce": NONCE}, "a", "sha")), \
                patch.object(client, "_api", side_effect=AssertionError("no mutation")):
            with self.assertRaises(transport.Pending):
                client.wait(RESUME, timeout=2, interval=1)

    def test_submit_refuses_pending_other_nonce(self):
        client = transport.Client("test")
        request = {"schema": "npr-chat/2", "op": "play", "nonce": RESUME, "payload": {}}
        def read(name, ref):
            self.assertEqual(ref, "pinned")
            return ({"nonce": NONCE if name == "NPR_REQUEST.json" else "older-nonce"}, None, "sha")
        with patch.object(client, "_head", return_value="pinned"), patch.object(client, "_file", side_effect=read), \
                patch.object(client, "_api", side_effect=AssertionError("no write")):
            with self.assertRaises(transport.TransportConflict):
                client.submit(request)

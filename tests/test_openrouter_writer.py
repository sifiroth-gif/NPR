"""Offline free GLM transport checks. No external API or campaign writes."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from rpg_engine import deepseek_writer as writer
from test_literary_agent import LiteraryAgent
from test_isolated_turn import fixture


class OpenRouterWriter(unittest.TestCase):
    def packet(self, root):
        return LiteraryAgent().packet(fixture(root))

    def test_glm_payload_and_legacy_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            packet = self.packet(Path(tmp))
            context = {"prose": "whole episode"}
            with patch.dict(os.environ, {"NPR_WRITER_PROVIDER": "openrouter"}):
                for mode, effort in (("standard", "low"), ("extended", "low"),
                                     ("reflective", "medium")):
                    packet["writing_mode"] = mode
                    p = writer.model_payload(packet, context)
                    self.assertEqual(p["model"], writer.GLM_MODEL)
                    self.assertEqual(p["reasoning"]["effort"], effort)
                    self.assertNotIn("thinking", p)
                    self.assertFalse(p["provider"]["allow_fallbacks"])
                    self.assertTrue(all(v == 0 for v in p["provider"]["max_price"].values()))
                    self.assertEqual(json.loads(p["messages"][1]["content"]), context)
            with patch.dict(os.environ, {"NPR_WRITER_PROVIDER": "deepseek"}):
                self.assertEqual(writer.model_payload(packet, context)["model"], writer.MODEL)
            with patch.dict(os.environ, {"NPR_WRITER_PROVIDER": "unknown"}):
                with self.assertRaises(ValueError):
                    writer.model_payload(packet, context)

    def test_generation_and_receipt_reject_model_or_charge_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = self.packet(root)
            (root / writer.REQUEST).write_text(json.dumps(packet), encoding="utf-8")
            completion = {"model": writer.GLM_MODEL, "usage": {"cost": 0},
                          "choices": [{"message": {"content": "Проза.\n\n**Ход Шики.**"},
                                       "finish_reason": "stop"}]}
            with patch.dict(os.environ, {"NPR_WRITER_PROVIDER": "openrouter",
                                         "OPENROUTER_API_KEY": "test-key"}), \
                 patch.object(writer.urllib.request, "build_opener") as opener:
                response = MagicMock()
                opener.return_value.open.return_value.__enter__.return_value = response
                response.read.return_value = json.dumps(completion).encode()
                receipt = writer.generate(root)
                self.assertEqual(receipt["model"], writer.GLM_MODEL)
                self.assertTrue(writer.can_publish(root, receipt))
                sent = opener.return_value.open.call_args.args[0]
                self.assertEqual(sent.full_url, writer.PROVIDERS["openrouter"][1])
                self.assertEqual(json.loads(sent.data)["model"], writer.GLM_MODEL)
                for bad in (dict(completion, model="other:free"),
                            dict(completion, usage={"cost": 0.01})):
                    response.read.return_value = json.dumps(bad).encode()
                    with self.assertRaises(ValueError):
                        writer.generate(root)
            with patch.dict(os.environ, {"NPR_WRITER_PROVIDER": "deepseek"}):
                self.assertFalse(writer.can_publish(root, receipt))

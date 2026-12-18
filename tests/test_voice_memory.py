import json
from pathlib import Path
import tempfile
import subprocess
import sys
from types import SimpleNamespace
import unittest

from rpg_engine import voice_memory as voice, history_access
from rpg_engine.agent_api import sha_text


class VoiceTest(unittest.TestCase):
    def test_fresh_process_import_order(self):
        root = Path(__file__).resolve().parents[1]
        for module in ('wiki', 'history_access', 'presence', 'voice_memory'):
            with self.subTest(module=module):
                result = subprocess.run([sys.executable, '-c', f'from rpg_engine import {module}'],
                                        cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_explicit_literary_speech_not_an_unattributed_reply(self):
        gm = ("— Буду в три, — сказал Итачи.\n\n"
              "— Не торопись, — Карин ответила тихо.\n\n"
              "— Хорошо.\n\nИтачи посмотрел в окно.\n\n"
              "**Итачи:** — Письмо получено.\n\n**Дата:** 17 сентября.")
        self.assertEqual(list(voice.explicit(gm)), [
            ("Итачи", "Буду в три,", "сказал Итачи"),
            ("Карин", "Не торопись,", "Карин ответила"),
            ("Итачи", "Письмо получено.", "**Итачи:**")])

    def test_graph_uses_accepted_edition_and_exact_speaker(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state/"archive").mkdir()
            (state/"recovery").mkdir()
            old = {"id":"s48.text.025","gm":"— Я не приду, — сказал Итачи.","kind":"play"}
            new = {**old,"gm":"— Буду в три, — сказал Итачи."}
            (state/"archive/session-048-turns.jsonl").write_text(
                "\n".join(json.dumps(r,ensure_ascii=False) for r in (old,new)))
            (state/"recovery/RETRACTED_TURNS.json").write_text(json.dumps(
                {"versions":{old["id"]:[history_access.turn_digest(old)]}}))
            store = {"itachi":{"id":"itachi","name":"Итачи","aliases":[],
                               "first":"s48.text.025","history":[],"sources":[]}}
            voices, graph = voice.collect(state,store,new["id"])
            self.assertEqual([r["quote"] for r in voices["itachi"]],["Буду в три,"])
            self.assertEqual(graph["actors"]["itachi"][0]["relation"],"explicit_speech")

    def test_samples_recheck_accepted_text_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)
            (state/"memory/npc").mkdir(parents=True)
            gm="— Буду в три, — сказал Итачи."
            item={"turn":"s48.text.025","quote":"Буду в три,","attribution":"сказал Итачи",
                  "scene_sha256":sha_text(gm)}
            (state/"memory/npc/itachi.voice.json").write_text(json.dumps([item]))
            m=SimpleNamespace(state=state,ctx=SimpleNamespace(nxt={"cursor":"s48.text.025"}),
                              scene=lambda _:{"gm":gm})
            self.assertEqual(voice.samples(m,"itachi"),[item])
            m.scene=lambda _:{"gm":"Другая редакция."}
            self.assertEqual(voice.samples(m,"itachi"),[])

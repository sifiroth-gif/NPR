import copy
import json
import unittest

from rpg_engine import scene_pipeline as pipeline


def fixture():
    return {
        "next": {"secret": "NEXT_ONLY_987"},
        "plan_file": {"content": "GM_ONLY_987", "sha": "a" * 40},
        "turn": {"at": "0028-04-11T09:25:00", "place": "Контора",
                 "player": "Добрый день.", "d": {"scene": {"present": ["npc"]},
                 "chakra": {"spend": [{"cost": 2}]}, "cast": {"npc": {"name": "Нацуми"}}}},
        "decision": {"cause": "CAUSE_ONLY_987"},
        "visible": {"previous_scene": "Нацуми ждёт.", "setting": "Контора",
                    "people": "Нацуми говорит негромко.", "boundary": "До ответа игрока."},
        "allowed_states": ["npc"],
    }


GM = "**Мугами Шики:** — Добрый день.\n\n**Нацуми:** — Здравствуйте.\n\n**Ход Шики.**"


def report():
    return {"line": "Поздоровались.", "situation": "Нацуми ответила.", "pressure": "Ожидает.",
            "states": {"npc": "Поздоровалась."}, "coverage": {"actions": []}, "evidence": {},
            "editorial": {k: {"ok": True, "reason": "Проверено", "quote": "Здравствуйте."}
                          for k in pipeline.CRITERIA}}


def bridge(mode, bundle, draft=None, editorial=None):
    if mode == "lock":
        return {"writer": {"at": bundle["turn"]["at"], "place": "Контора",
                           "player": bundle["turn"]["player"], "result": "Ответ.",
                           "change": "Приветствие.", "acts": ["Нацуми ответила."],
                           "observations": []}, "receipt": {"marks": []}}
    return dict(bundle["turn"], gm=draft["gm"])


class ScenePipelineTest(unittest.TestCase):
    def test_isolated_payloads_and_immutable_mechanics(self):
        requests = []
        bundle = fixture()
        snapshot = copy.deepcopy(bundle)
        def ask(role, system, data):
            requests.append((role, system, copy.deepcopy(data)))
            return GM if role == "writer" else json.dumps(report(), ensure_ascii=False)
        final = pipeline.run_pipeline(bundle, ask, bridge=bridge,
                                      inspect=lambda *_: {"mechanical_ok": True})
        self.assertEqual([x[0] for x in requests], ["writer", "keeper"])
        for secret in ("NEXT_ONLY_987", "GM_ONLY_987", "CAUSE_ONLY_987", "chakra", "plan_file"):
            self.assertNotIn(secret, json.dumps(requests[0][2], ensure_ascii=False))
        self.assertEqual(final["gm"], GM)
        self.assertEqual(final["d"]["chakra"], bundle["turn"]["d"]["chakra"])
        self.assertEqual(final["d"]["cast"]["npc"]["name"], "Нацуми")
        self.assertEqual(final["d"]["cast"]["npc"]["state"], "Поздоровалась.")
        self.assertEqual(bundle, snapshot)

    def test_reject_bad_keeper_before_submit(self):
        for bad in ("foreign", "failed", "quote", "extra"):
            r = report()
            if bad == "foreign": r["states"]["unknown"] = "x"
            if bad == "failed": r["editorial"]["prose"]["ok"] = False
            if bad == "quote": r["editorial"]["prose"]["quote"] = "missing"
            if bad == "extra": r["chakra"] = {}
            called = []
            def check(mode, *args):
                called.append(mode)
                return bridge(mode, *args)
            with self.assertRaises(ValueError):
                pipeline.run_pipeline(fixture(), lambda role, *_: GM if role == "writer" else json.dumps(r),
                                      bridge=check, inspect=lambda *_: {"mechanical_ok": True})
            self.assertNotIn("submit", called)

    def test_reject_unknown_visible_fields(self):
        b = fixture()
        b["visible"]["next"] = b["next"]
        with self.assertRaises(ValueError):
            pipeline.run_pipeline(b, lambda *_: self.fail("model must not be called"), bridge=bridge)

    def test_reject_preflight_failure_and_remote_by_default(self):
        with self.assertRaisesRegex(ValueError, "Preflight"):
            pipeline.run_pipeline(fixture(), lambda role, *_: GM if role == "writer" else json.dumps(report()),
                                  bridge=bridge, inspect=lambda *_: {"mechanical_ok": False, "errors": ["bad"]})
        with self.assertRaises(ValueError):
            pipeline.FreshChat("https://example.com/v1/chat/completions", "writer", "keeper")
        pipeline.FreshChat("http://127.0.0.1:8080/v1/chat/completions", "writer", "keeper")


if __name__ == "__main__":
    unittest.main()

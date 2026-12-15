import copy
import hashlib
import json
import shutil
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
    def test_live_writer_gets_combat_reference_without_editorial_receipt(self):
        bundle = fixture()
        bundle["turn"]["id"] = "s46.text.034"
        bundle["next"]["fight"] = {"active": {"hidden": "MECHANICS_987"}}
        notes = report()
        del notes["editorial"]
        notes["coverage"] = {"mode": "semantic-v1", "units": []}
        roles = []

        def ask(role, system, data):
            roles.append(role)
            if role == "writer":
                material = data["literary_material"]
                self.assertIn("## L2", material["excerpt"])
                self.assertIn("Референс 6", material["sample"])
                self.assertNotIn("MECHANICS_987", str(data))
                return GM
            self.assertIn("semantic-v1", system)
            self.assertNotIn("editorial", system)
            return json.dumps(notes)

        pipeline.run_pipeline(bundle, ask, bridge=bridge, inspect=lambda *_: {"mechanical_ok": True})
        self.assertEqual(roles, ["writer", "keeper"])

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


    @unittest.skipUnless(shutil.which("node"), "Node for existing JS gate")
    def test_real_bridge_and_python_preflight(self):
        from rpg_engine import narrative
        start = "0028-04-11T09:21:00"
        end = "0028-04-11T09:25:00"
        predecessor, ident = "s38.text.072", "s38.text.073"
        blob = "a" * 40
        plan = {"schema": "npr-narrative-plan/1", "id": "test", "after": predecessor,
                "start": start, "truth": "HIDDEN_CAUSE_987", "sources": {"anchor": "test"},
                "actors": {"npc": {"beliefs": {}}}, "signals": {},
                "events": [{"id": "e01", "at": end, "actor": "npc",
                            "change": "NPC отвечает", "needs": [], "blocks": [],
                            "terminal": False, "clues": []},
                           {"id": "e02", "at": "0028-04-12T10:00:00", "actor": "npc",
                            "change": "Первый исход", "needs": ["e01"], "blocks": ["e03"],
                            "terminal": True, "clues": []},
                           {"id": "e03", "at": "0028-04-12T10:00:00", "actor": "npc",
                            "change": "Второй исход", "needs": ["e01"], "blocks": ["e02"],
                            "terminal": True, "clues": []}]}
        content = json.dumps(plan, ensure_ascii=False)
        source = {"repo": "owner/private", "ref": "b" * 40, "path": "test.GM_ONLY.json",
                  "blob": blob, "digest": hashlib.sha256(content.encode()).hexdigest()}
        attachment = {"schema": narrative.SCHEMA, "id": "test", "after": predecessor,
                      "source": source}
        bundle = {"next": {"cursor": predecessor, "next_id": ident, "lag": {"at": start},
                           "narrative": narrative.context(attachment, None, predecessor)},
                  "plan_file": {"sha": blob, "content": content},
                  "turn": {"schema": "npr-turn/2", "id": ident, "at": end,
                           "place": "Контора", "player": "Добрый день.",
                           "review": {"predecessor": predecessor},
                           "d": {"scene": {"present": ["npc"]}}},
                  "decision": {"result": "Нацуми ответила.", "cause": "Она свободна.",
                               "change": "Приветствие.", "acts": ["Нацуми ответила."],
                               "disclosures": []},
                  "visible": fixture()["visible"], "allowed_states": ["npc"]}
        def ask(role, system, data):
            self.assertNotIn("HIDDEN_CAUSE_987", json.dumps(data, ensure_ascii=False))
            return GM if role == "writer" else json.dumps(report(), ensure_ascii=False)
        final = pipeline.run_pipeline(bundle, ask)
        self.assertEqual(final["gm"], GM)
        self.assertEqual(final["narrative"]["marks"], [{"id": "e01", "at": end}])
        narrative.validate(final)


if __name__ == "__main__":
    unittest.main()

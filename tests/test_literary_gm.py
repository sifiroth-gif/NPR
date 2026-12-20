"""Regression cases for story navigation. Fixtures have no campaign facts."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rpg_engine import hot, literary_gm, nextpack, overlay
from rpg_engine.episode import Episode


BASE, NEXT = "s48.text.074", "s48.text.075"
NOW = "0028-09-17T19:45:00"


def state():
    return {"cursor": {"id": BASE, "seq": 74, "at": NOW, "place": "Порт"}, "session": 48,
            "scene": {"place": "Порт", "present": ["shiki", "pilot"], "as_of": BASE},
            "threads": {
                "passage": {"state": "Рейс отложен", "turn": "s48.text.012",
                            "actors": ["pilot"], "assets": ["boat"], "hides": "NEVER"},
                "repairs": {"state": "Начался ремонт", "turn": "s47.text.100", "assets": ["boat"]}},
            "_plot": {"endings": ["NEVER"]}, "_psyche": {"pilot": {"thought": "NEVER"}}}


def packet():
    return {"cursor": BASE, "next_id": NEXT, "lag": {"at": NOW, "recorded_turn": BASE}}


def move(ident, **scene):
    return {"schema": hot.TURN_SCHEMA, "kind": "play", "id": ident, "at": NOW, "place": "Порт",
            "player": "Сколько стоит переправа?", "gm": "— Сколько стоит переправа? — спросил Шики.\n\n— Переправа бесплатная.",
            "review": {"predecessor": BASE}, "d": {"scene": {"present": ["shiki", "pilot"], **scene}}}


class LiteraryGMTest(unittest.TestCase):
    def test_intersection_is_sourced_and_does_not_change_the_world(self):
        world = state()
        for i in range(10):
            world["threads"][f"noise{i}"] = {"turn": "s48.text.040", "actors": ["shiki"]}
        before = copy.deepcopy(world)
        result = literary_gm.compose(world, packet())
        self.assertEqual(world, before)
        self.assertEqual(result["intersections"], [{"lines": ["passage", "repairs"], "asset": "boat"}])
        self.assertEqual(result["threads"][0]["present"], ["pilot"])
        self.assertEqual(result["threads"][1]["turn"], "s47.text.100")
        self.assertEqual(result["more"], 7)
        self.assertNotIn("NEVER", str(result))
        self.assertNotIn("must", result)

    def test_resolved_missing_private_future_and_unrelated(self):
        world = state()
        world["threads"]["repairs"]["actors"] = ["pilot"]
        self.assertEqual(literary_gm.compose(world, packet())["intersections"][0]["actor"], "pilot")
        hot._apply_delta(world, {"threads": {"passage": {"closed": "Отменён"}}}, move(BASE))
        world["threads"].update({"void": {}, "hidden": {"gm_only": True, "turn": BASE},
                                 "late": {"turn": NEXT}, "deleted": {"turn": BASE, "closed": "done"}})
        world["scene"]["present"] = ["shiki"]
        result = literary_gm.compose(world, packet())
        self.assertNotIn("intersections", result)
        self.assertEqual([r["id"] for r in result["threads"]], ["repairs"])
        self.assertEqual(result["threads"][0]["via"], "background")
        focus = literary_gm.compose(world, packet(), player="Начался ремонт лодки?")
        self.assertEqual(focus["threads"][0]["via"], "words")

    def test_episode_navigation_uses_only_played_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"archive").mkdir()
            rows = [move("s48.text.068"), move("s48.text.069"), move("s48.text.070"),
                    move("s48.text.071"), move("s48.text.072"), move("s48.text.073"), move(NEXT)]
            rows[0]["place"] = "Дом"
            rows[1]["kind"] = "technical"
            rows[2]["gm"] = "Его перебили."
            rows[3]["player"] = "Мастеру, переправа?"
            rows[4]["kind"] = "ooc"
            (root/"archive/session-048-turns.jsonl").write_text(
                "\n".join(map(json.dumps, rows)), encoding="utf-8")
            e = Episode(root, packet(), {BASE: move(BASE)})
            result = literary_gm.compose(state(), packet(), e)
            self.assertEqual(result["returns"], [["s48.text.073", BASE]])
            self.assertNotIn("переправа", str(result))
            self.assertNotIn("returns", literary_gm.compose(state(), packet(), e, player="Ложусь спать"))

    def test_pack_and_blocked_write_preserve_original_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = state()
            brief = {"cursor": world["cursor"], "turn_file": {"turn": BASE}}
            def write():
                return nextpack.write(tmp, world, brief, {})
            first = write()
            self.assertEqual(first["story"]["as_of"], BASE)
            before = nextpack._size({k:v for k,v in first.items() if k != "story"})
            with patch.object(nextpack, "TARGET_BYTES", before+1):
                small = write()
                self.assertNotIn("story", small)
                self.assertEqual(nextpack._size(small), before)
            write()
            self.assertNotIn("story", nextpack.write_blocked(tmp, BASE, ["fault"], rule="stop"))

    def test_stale_index_never_survives_projection(self):
        p = packet()
        for bad in ({"state_errors": ["gap"]}, {"fold_errors": ["gap"]},
                    {"lag": {"recorded_turn": NEXT}}, {"cursor": NEXT},
                    {"next_id": "s48.text.074"}):
            self.assertFalse(literary_gm.compose(state(), dict(p, **bad)))
        p["story"] = literary_gm.compose(state(), p)
        self.assertNotIn("story", overlay.project(dict(p, fold_errors=["bad"]), []))
        projected = overlay.project(p, [{"turn": move(NEXT), "sha": "a"*40}])
        self.assertEqual(projected["cursor"], NEXT, projected.get("lag_status"))
        self.assertNotIn("story", projected)
        self.assertIn("story", p)

    def test_local_pressure_does_not_follow_the_player_across_scenes(self):
        world = state()
        world["scene"]["pressure"] = "Давняя неподтверждённая запись"
        world["offscreen"] = {"clocks": {"boat": {"due": NOW}}}
        def apply(turn):
            hot._apply_delta(world, turn["d"], turn)
            return world["scene"]
        self.assertNotIn("pressure", apply(move(NEXT)))
        self.assertEqual(apply(move(NEXT, pressure="Отлив", pressure_from="s01.text.001"))["pressure_from"], NEXT)
        self.assertEqual(apply(move("s48.text.076"))["pressure"], "Отлив")
        self.assertNotIn("pressure", apply(move("s48.text.077", present=["shiki"])))
        apply(move("s48.text.078", pressure="Крик"))
        self.assertNotIn("pressure", apply(dict(move("s48.text.079"), place="Дом")))
        self.assertEqual(world["offscreen"]["clocks"]["boat"]["due"], NOW)
        self.assertIn("passage", world["threads"])

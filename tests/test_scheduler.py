import unittest
from rpg_engine import scheduler


class SchedulerTests(unittest.TestCase):
    start = "0028-09-16T19:00:00"
    event = "0028-09-16T19:10:00"
    end = "0028-09-16T19:17:00"
    player = "Первая фраза. Вторая фраза. #поднимаюсь#"
    card = {"source": "chapter:e12", "at": event, "kind": "chapter",
            "priority": "interrupt_if_accessible", "conditional": False}

    def test_interruption_keeps_prefix_and_stops_at_event(self):
        result = scheduler.confirm(self.player, self.start, self.event, self.end, [self.card],
                                   {"source": "chapter:e12", "at": self.event, "visible": "Слышен взрыв",
                                    "units": [{"outcome": "interrupted", "performed": "Первая фраза."},
                                              {"outcome": "deferred", "performed": ""}]})
        self.assertEqual(result["at"], self.event)
        self.assertEqual(result["planned_until"], self.end)
        self.assertEqual(result["units"][1]["outcome"], "deferred")

    def test_cannot_ignore_interrupt_or_shift_time(self):
        with self.assertRaises(ValueError):
            scheduler.confirm(self.player, self.start, self.end, self.end, [self.card])
        with self.assertRaises(ValueError):
            scheduler.confirm(self.player, self.start, self.end, self.end, [self.card],
                              {"source": "chapter:e12", "at": self.end, "visible": "Взрыв", "units": []})
        self.assertIsNone(scheduler.confirm(self.player, self.start, self.end, self.end, [self.card],
                          background=[{"source": "chapter:e12", "reason": "Вне доступности восприятия"}]))

    def test_no_later_action_or_invented_words(self):
        for units in ([{"outcome": "interrupted", "performed": "Чужая фраза"},
                       {"outcome": "deferred", "performed": ""}],
                      [{"outcome": "interrupted", "performed": "Первая фраза."},
                       {"outcome": "done", "performed": "поднимаюсь"}]):
            with self.assertRaises(ValueError):
                scheduler.confirm(self.player, self.start, self.event, self.end, [self.card],
                                  {"source": "chapter:e12", "at": self.event, "visible": "Взрыв", "units": units})

    def test_clock_cards_no_secret_payload(self):
        world = {"offscreen": {"clocks": {"secret": {"due": self.event, "what": "hidden", "interrupt": True}}}}
        rows = scheduler.world_cards(world, self.start, self.end)
        self.assertEqual(rows[0]["at"], self.event)
        self.assertEqual(rows[0]["priority"], "interrupt_if_accessible")
        self.assertNotIn("hidden", str(rows))
        self.assertEqual(scheduler.world_cards(world, self.start, "0028-09-16T19:09:00"), [])

    def test_only_absent_already_decided_plans_can_cross_grace(self):
        from rpg_engine import will
        base = {"due": "0028-09-16T18:10:00", "if_unopposed": "Письмо отправлено."}
        def decision(plan, *, here=(), always=(), extra=()):
            world = {"_psyche": {"courier": {"intent": {"send": plan}}}}
            cards = scheduler.world_cards(world, self.start, self.end)
            return scheduler.routine_background(world, self.start, self.end, [*cards, *extra], here, always)
        self.assertEqual(decision(base)[0]["npc"], "courier")
        for changed in ({"interrupt": True}, {"canon": True}, {"against_shiki": "да"},
                        {"causal": {"review_required": True}}, {"due": self.event},
                        {"if_unopposed": ""}):
            self.assertIsNone(decision({**base, **changed}), changed)
        self.assertIsNone(decision(base, here=["courier"]))
        self.assertIsNone(decision(base, always=["courier"]))
        self.assertIsNone(decision(base, extra=[self.card]))
        causal = {"step": "отправить", "options": [
            {"requires": [], "status": "fulfilled", "outcome": "Квитанция получена."}]}
        world = {"cursor": {"id": "s47.text.001", "at": self.end},
                 "_psyche": {"courier": {"intent": {"send": base, "copy": {**base, "next": "отправить", "causal": causal}}}}}
        cards = scheduler.world_cards(world, self.start, self.end)
        expected = scheduler.routine_background(world, self.start, self.end, cards, [])
        self.assertEqual(len(expected), 2)
        self.assertNotIn("_will", world)
        will.advance(world)
        scheduler.check_background(world, "s47.text.001", expected)
        self.assertEqual(will.advance(world), [])
        world["_will"]["happened"] *= 2
        with self.assertRaises(ValueError):
            scheduler.check_background(world, "s47.text.001", expected)

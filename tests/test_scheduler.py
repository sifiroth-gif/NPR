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

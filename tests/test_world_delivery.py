import copy
import unittest
from rpg_engine import news, will, obligations, nextpack, aging


def state():
    return {"cursor": {"id": "s14.text.023", "at": "0010-04-11T21:30:00"},
            "scene": {"present": ["shiki"]},
            "_will": {"happened": []}, "_psyche": {}}


def event(i=0):
    return {"npc": "a", "plan": "p", "at": "0010-04-10T10:00:00",
            "turn": f"s14.text.{i+1:03}", "status": "fulfilled", "outcome": f"Письмо {i} доставлено",
            "against_shiki": "интерес", "shown": 3}


class WorldDeliveryTest(unittest.TestCase):
    def test_same_plan_at_same_time_distinct_events(self):
        h = state()
        h["_will"]["happened"] = [event(0), event(1)]
        news.migrate(h)
        ids = [x["id"] for x in h["_will"]["happened"]]
        self.assertEqual(len(set(ids)), 2)
        news.migrate(h)
        self.assertEqual(ids, [x["id"] for x in h["_will"]["happened"]])

    def test_name_is_not_delivery_and_receipt_idempotent(self):
        h = state()
        e = event()
        h["_will"]["happened"] = [e]
        state_ = news.migrate(h)
        state_["current"] = dict(e, text="Письмо доставлено", markers=["минас"], set=aging._ordinal("s14.text.024"), set_at="0010-05-01T10:00:00")
        h["cursor"].update(id="s14.text.024", at="0010-05-01T10:00:00")
        news.step(h, [{"id": "s14.text.024", "gm": "**Врач:** — Минасэ."}])
        self.assertIn("current", state_)
        self.assertEqual(state_["delivered"], 0)
        quote = "Письмо доставлено."
        turn = {"id": "s14.text.025", "at": "0010-05-01T10:01:00", "gm": "**Врач:** — " + quote,
                "d": {"news_delivered": [{"id": e["id"], "channel": "told_in_scene", "quote": quote}]}}
        news.accept(h, turn)
        news.accept(h, turn)
        self.assertEqual(state_["delivered"], 1)
        self.assertNotIn("current", state_)
        self.assertEqual(e["news"], "delivered")

    def test_invalid_quote_or_unknown_event_rejected(self):
        h = state()
        for gm, ident in (("**Мугами Шики:** — Письмо доставлено.", news.event_id(event())),
                          ("**Врач:** — Письмо доставлено.", news.event_id(event()))):
            with self.assertRaises(ValueError):
                news.accept(h, {"id": "s14.text.024", "at": "0010-04-11T21:31:00", "gm": gm,
                                "d": {"news_delivered": [{"id": ident, "channel": "told_in_scene",
                                                           "quote": "Письмо доставлено."}]}})

    def test_important_events_survive_long_skip_and_history_limit(self):
        h = state()
        h["_will"]["happened"] = [event(i) for i in range(40)]
        h["cursor"]["at"] = "0012-04-11T21:30:00"
        will.advance(h)
        self.assertEqual(len(news.pending(h)), 40)
        self.assertEqual(len(h["_will"]["happened"]), 40)

    def test_orphaned_legacy_offer_retained(self):
        h = state()
        h["_will"]["news"] = {"current": {"text": "Старая весть", "npc": "a", "plan": "p", "at": "0010-04-10T10:00:00"}}
        state_ = news.migrate(h)
        ident = state_["current"]["id"]
        self.assertTrue(news.EVENT_ID.fullmatch(ident))
        self.assertEqual(news.migrate(h)["current"]["id"], ident)
        self.assertTrue(state_["current"]["legacy_offer"])

    def test_queue_not_truncated_and_ack_is_stable(self):
        h = state()
        candidates = [("scene", f"обязанность {i}", None) for i in range(7)]
        texts, ids, rest = obligations.select(h, candidates)
        self.assertEqual((len(texts), len(rest)), (3, 4))
        self.assertEqual(len(h["_will"]["obligations"]), 7)
        obligations.accept(h, {"id": "s14.text.024", "d": {"must_done": ids}})
        h["cursor"]["id"] = "s14.text.024"
        _, next_ids, rest = obligations.select(h, candidates)
        self.assertFalse(set(ids) & set(next_ids))
        self.assertEqual(len(rest), 1)

    def test_all_due_plans_reach_queue(self):
        h = state()
        h["scene"]["present"] += ["a"]
        h["_psyche"]["a"] = {"intent": {str(i): {"due": "0010-04-11T20:00:00", "next": str(i)}
                                        for i in range(6)}}
        pack = nextpack.build(h, {"cursor": h["cursor"]}, {}, [])
        self.assertEqual(len(pack["must"]), 3)
        self.assertGreaterEqual(len(pack["must_pending"]["items"]), 3)
        self.assertEqual(sum(row["kind"] == "due" for row in h["_will"]["obligations"].values()), 6)

    def test_portrayal_carries_current_voice_and_motive_for_current_cast(self):
        h = state()
        h["scene"]["present"].append("a")
        h["cast"] = {
            "a": {"name": "Рэй", "voice": "О долгах говорит рублено.", "wants": "Вернуть напарника.",
                  "since": {"voice": h["cursor"]["id"]}, "hides": "Закрытая подробность"},
            "b": {"name": "Кэй", "voice": "Разговаривает с учениками на ходу."},
        }
        pack = nextpack.build(h, {"cursor": h["cursor"]}, {}, [])
        self.assertEqual(set(pack["present"]), {"a"})
        self.assertEqual(pack["present"]["a"]["portrayal"], {
            "voice": {"value": "О долгах говорит рублено.", "source": h["cursor"]["id"]},
            "wants": {"value": "Вернуть напарника."},
        })
        self.assertNotIn("Закрытая подробность", str(pack))

    def test_literary_diagnostic_and_completed_plan_do_not_become_obligations(self):
        h = state()
        h["scene"]["present"].append("a")
        h["_psyche"]["a"] = {
            "intent_done": [{"key": "guard", "status": "fulfilled", "against_shiki": "сторожить ворота"}],
        }
        h["_will"]["touched"] = {"a": h["cursor"]["id"]}
        old_id = obligations.key("favor", "Принудительный отказ")
        h["_will"]["obligations"] = {old_id: {"kind": "favor", "text": "Принудительный отказ"}}
        e = event()
        ident = news.event_id(e)
        p = nextpack.build(h, {"cursor": h["cursor"]}, {}, [],
                           news={"id": ident, "must": "Весть с доступным каналом"},
                           extra={"favor": "Проверить мотив уступки"})
        self.assertEqual(p["news_id"], ident)
        self.assertEqual(p["news_offer"], "Весть с доступным каналом")
        self.assertNotIn("must", p)
        self.assertEqual(p["scene_review"]["cue"], "Проверить мотив уступки")
        self.assertNotIn("must_pending", p)
        self.assertEqual(h["_will"]["obligations"][old_id]["inactive"], h["cursor"]["id"])

    def test_scene_duration_without_news_is_advisory(self):
        h = state()
        p = nextpack.build(h, {"cursor": h["cursor"]}, {}, [], news={"must": "Сцена идёт 12 ходов."})
        self.assertEqual(p["scene_review"]["cue"], "Сцена идёт 12 ходов.")
        self.assertNotIn("must", p)
        self.assertEqual(h["_will"]["obligations"], {})

    def test_rotation_preserves_old_offer_and_allows_next_event(self):
        h = state()
        e = event()
        h["_will"]["happened"] = [e]
        st = news.migrate(h)
        st["current"] = {"text": "Старая весть", "npc": "b", "plan": "p", "at": e["at"],
                         "set": aging._ordinal("s14.text.023"), "set_at": h["cursor"]["at"]}
        ident = news.migrate(h)["current"]["id"]
        h["cursor"].update(id="s14.text.036", at="0010-04-12T10:00:00")
        news.step(h, [{"id": "s14.text.036", "gm": "Прошло время."}])
        self.assertIn(ident, st["deferred"])
        self.assertEqual(st["current"]["id"], e["id"])
        self.assertEqual(st["missed"], 0)

    def test_recent_consequence_precedes_old_high_weight_without_losing_history(self):
        h = state()
        old = dict(event(1), at="0009-04-10T10:00:00", canon=True)
        fresh = dict(event(2), at="0010-04-11T20:00:00")
        h["_will"]["happened"] = [old, fresh]
        st = news.migrate(h)
        self.assertEqual(news.pending(h)[0]["id"], fresh["id"])
        old["news"] = "offered"
        st["current"] = dict(old, text="Историческое событие",
                             set=aging._ordinal("s14.text.023"), set_at=h["cursor"]["at"])
        h["cursor"].update(id="s14.text.024", at="0010-04-11T21:31:00")
        news.step(h, [{"id": "s14.text.024", "gm": "Следующая реплика."}])
        self.assertIn(old["id"], st["deferred"])
        self.assertEqual(st["current"]["id"], fresh["id"])
        self.assertEqual(st["delivered"], 0)

    def test_same_cursor_queue_selection_is_idempotent(self):
        h = state()
        items = [("scene", str(i), None) for i in range(7)]
        first = obligations.select(h, items)
        self.assertEqual(obligations.select(h, items), first)

    def test_due_plan_cannot_be_closed_by_bare_ack(self):
        h = state()
        c = [("due", "plan", None)]
        _, ids, _ = obligations.select(h, c)
        obligations.accept(h, {"id": "s14.text.024", "d": {"must_done": ids}})
        self.assertEqual(obligations.select(h, c)[1], ids)

    def test_delayed_batch_deadline_resolves_before_later_turn(self):
        from rpg_engine import hot
        from tests.test_hot import turn
        h = state()
        h["session"] = 14
        h["cursor"]["seq"] = 23
        h["_psyche"]["a"] = {"intent": {"p": {"due": "0010-04-11T22:00:00",
                                      "goal": "уйти", "next": "уйти", "if_unopposed": "ушёл", "canon": True}}}
        first = turn(24, "0010-04-12T00:00:00", d={"scene": {"present": ["shiki"]}})
        first["id"] = "s14.text.024"
        hot.apply_turn(h, first)
        self.assertEqual(len(h["_will"]["happened"]), 1)
        self.assertNotIn("p", h["_psyche"]["a"]["intent"])
        later = turn(25, "0010-04-12T00:01:00", d={"scene": {"present": ["shiki", "a"]}})
        later["id"] = "s14.text.025"
        hot.apply_turn(h, later)
        self.assertEqual(len(h["_will"]["happened"]), 1)

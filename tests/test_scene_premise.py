import unittest
from rpg_engine import scene_premise as p


class ScenePremiseTest(unittest.TestCase):
    def setUp(self):
        self.data = {"cursor": "s50.text.055", "player": "Во сколько?", "visible_outcome": "Собеседник отвечает.",
                     "sources": {"s50.text.054": "С другом впервые за много лет можно проститься.\n\n**Ход Шики.**", "s50.text.055": "Он приглашает на погребение.\n\n**Ход Шики.**"}}
        self.assessment = {"meaning": "Вопрос о времени — участие в прощании, а не расписание.", "sources": ["s50.text.054", "s50.text.055"], "literary_question": "Будничный разговор о прощании с другом"}
        self.rules = {k: "Полный действующий текст" for k in p.RULE_FILES}
        self.reading = {"mode": "test", "passages": [{"id": "book", "text": "Дословный отрывок."}]}

    def test_same_model_two_steps(self):
        calls = []
        def gpt(stage, messages):
            calls.append((stage, messages))
            return self.assessment if stage == "assessment" else "Сцена"
        self.assertEqual(p.run(self.data, gpt, lambda q: self.reading, self.rules), "Сцена")
        self.assertEqual([x[0] for x in calls], ["assessment", "write"])
        self.assertEqual(calls[1][1]["user"]["literary_premise"], self.assessment)
        self.assertEqual(calls[1][1]["user"]["sources"], self.data["sources"])
        self.assertEqual(calls[1][1]["user"]["literary_material"], self.reading)
        self.assertEqual(calls[1][1]["user"]["player"], self.data["player"])
        self.assertIn("Полный действующий текст", calls[0][1]["system"])

    def test_future_source_not_accepted(self):
        self.data["sources"]["s50.text.056"] = "Будущее.\n\n**Ход Шики.**"
        with self.assertRaises(ValueError):
            p.assessment_request(self.data)

    def test_no_annotations_as_originals(self):
        with self.assertRaises(ValueError):
            p.compose(self.data, self.assessment, {"passages": [{"note": "annotation"}]}, self.rules)

    def test_missing_source_not_accepted(self):
        self.assessment["sources"] = ["s50.text.099"]
        with self.assertRaises(ValueError):
            p.compose(self.data, self.assessment, self.reading, self.rules)

    def test_seed_never_promotes_stale_sources(self):
        packet = {"cursor": "s50.text.055", "scene_context": {"as_of": "s50.text.054", "episode_sources": [{"id": "s50.text.053"}]}, "story": {"as_of": "s50.text.055", "across_place": [["s50.text.023", "s50.text.055"]]}}
        self.assertEqual(p.seed(packet)["source_ids"], ["s50.text.055", "s50.text.023"])
        packet["lag"] = {"recorded_turn": "s50.text.056"}
        self.assertEqual(p.seed(packet), {})
        packet.pop("lag")
        packet["fold_errors"] = ["broken"]
        self.assertEqual(p.seed(packet), {})

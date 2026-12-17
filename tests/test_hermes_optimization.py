import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpg_engine import archive_search, history_access, writer_context
from rpg_engine.writer_memory import _tokens


class WriterOptimizationTests(unittest.TestCase):
    def test_reference_prefix_and_exact_duplicate(self):
        data = {"player": "Смотрю", "people": {"nori": {"name": "Нори", "state": "Сидит", "stance": "Ждёт"}},
                "literary_memory": {"shiki_portrait": "Портрет", "current_shiki": {"body": "Устал"},
                    "family": {"karin": {"name": "Карин", "established": ["Жена"], "state": "Дома"}},
                    "people": {"nori": {"current": {"name": "Нори", "state": "Стоит"},
                        "card": "## Постоянное\nИмя\n## Сейчас\nСтоит\n## Характер\nСпокоен\n",
                        "author_only_character": {"mask": "Скрывает страх"},
                        "recent_history": ["Первичный источник"], "relationship_to_shiki": "Друг"}},
                    "relevant_player_corrections": ["Не забыть"]}}
        packed = writer_context.pack(data)
        self.assertEqual(next(iter(packed)), "literary_reference")
        self.assertEqual(packed["literary_reference"]["shiki_portrait"], "Портрет")
        self.assertEqual(packed["people"]["nori"], {"state": "Сидит", "stance": "Ждёт"})
        self.assertIn("Спокоен", packed["literary_reference"]["character_reference"]["nori"]["card_reference_sections"])
        self.assertIn("Стоит", packed["literary_memory"]["people"]["nori"]["card"])
        self.assertEqual(packed["literary_memory"]["current_shiki"], {"body": "Устал"})
        self.assertEqual(packed["literary_memory"]["relevant_player_corrections"], ["Не забыть"])
        self.assertEqual(packed["literary_memory"]["people"]["nori"]["recent_history"], ["Первичный источник"])
        self.assertEqual(data["people"]["nori"]["name"], "Нори")
        data["player"] = "Говорю"
        data["literary_memory"]["current_shiki"]["body"] = "Бодр"
        second = writer_context.pack(data)
        self.assertEqual(packed["literary_reference"], second["literary_reference"])
        self.assertNotEqual(packed["literary_memory"], second["literary_memory"])

    def test_index_matches_terms_and_respects_retractions_and_ceiling(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "archive").mkdir()
            path = root / "archive/session-001-turns.jsonl"
            a = {"id": "s01.text.001", "gm": "Парус балласт", "kind": "play"}
            b = {"id": "s01.text.002", "gm": "Парус", "kind": "play"}
            c = {"id": "s01.text.003", "gm": "Парус балласт", "kind": "play"}
            def write(rows):
                path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            write([a, b, c])
            with patch.dict(os.environ, {"NPR_WRITER_INDEX_DIR": str(root / "cache")}):
                def search(versions):
                    return archive_search.candidates(root, versions, (1, 2), _tokens("парус балласт"), _tokens)
                self.assertEqual(search({}), {a["id"]: 2, b["id"]: 1})
                self.assertEqual(search({a["id"]: [history_access.turn_digest(a)]}), {b["id"]: 1})
                write([a, {**b, "gm": "Лодка"}, c])
                self.assertEqual(search({a["id"]: [history_access.turn_digest(a)]}), {})

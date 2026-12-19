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

    def test_shared_wire_keeps_full_rules_corrections_and_exact_text_once(self):
        correction = "Прямая поправка игрока. " * 40
        scene = "Дословная сцена из журнала. " * 60
        corrections = [{"correction": correction, "source_turns": ["s48.text.001"]}]
        raw = {"shared_game_context": {"NEXT": {"quote": scene},
                    "GM_BRIEF": {"quote": scene}, "PLAYER_CORRECTIONS": corrections},
               "literary_memory": {"shiki_portrait": "Подмножество SHIKI.md",
                   "relevant_player_corrections": [correction],
                   "history": {"s48.text.001": scene}}}
        packed = writer_context.pack(raw)
        self.assertEqual(packed["literary_reference"]["PLAYER_CORRECTIONS"], corrections)
        self.assertEqual(packed["shared_game_context"]["PLAYER_CORRECTIONS"],
                         {"$same_as": "input#/literary_reference/PLAYER_CORRECTIONS"})
        self.assertEqual(json.dumps(packed, ensure_ascii=False).count(scene), 1)
        self.assertEqual(json.dumps(packed, ensure_ascii=False).count(correction), 1)
        self.assertEqual(raw["shared_game_context"]["GM_BRIEF"]["quote"], scene)
        recall = writer_context.pack_lookup({"gm": scene, "other": "Новое"}, packed)
        self.assertEqual(recall["other"], "Новое")
        self.assertTrue(recall["gm"]["$same_as"].startswith("input#/"))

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


class TransportOptimizationTests(unittest.TestCase):
    def test_normal_cas_does_not_prefetch(self):
        from rpg_engine import chat_bridge
        from unittest.mock import Mock
        state, pins, models = object(), object(), object()
        capsule = {"basis": "a" * 40}
        turn = {"id": "s01.text.002", "gm": "Дословно"}
        saved = {**turn, "content_sha": "b" * 40}
        emit = Mock()
        with patch.object(chat_bridge.gitio, "git", return_value=b"old-head\n"), \
                patch.object(chat_bridge.gitio, "_fetch", side_effect=AssertionError("redundant fetch")), \
                patch.object(chat_bridge.gitio, "publish", return_value=saved) as publish:
            result = chat_bridge._save_live(state, pins, capsule, turn, models, emit)
        publish.assert_called_once_with(state, "old-head", capsule["basis"], turn, allow_fold_advance=True)
        self.assertEqual(result["gm"], turn["gm"])
        self.assertEqual(emit.call_args.args[0]["mode"], "optimistic")

    def test_fold_retry_revalidates_same_prose(self):
        from rpg_engine import chat_bridge
        from contextlib import nullcontext
        from unittest.mock import Mock
        state, fresh, pins, models = object(), object(), object(), object()
        capsule = {"basis": "a" * 40}
        turn = {"id": "s01.text.002", "gm": "Дословно"}
        saved = {**turn, "content_sha": "b" * 40}
        restored = Mock()
        emit = Mock()
        with patch.object(chat_bridge.gitio, "git", return_value=b"old-head\n"), \
                patch.object(chat_bridge.gitio, "publish", side_effect=[
                    chat_bridge.gitio.FoldAdvanced("new-head"), saved]) as publish, \
                patch.object(chat_bridge.gitio, "snapshot", return_value=nullcontext(fresh)), \
                patch.object(chat_bridge, "_restore", return_value=restored):
            result = chat_bridge._save_live(state, pins, capsule, turn, models, emit)
        restored._check_transition.assert_called_once_with(turn)
        self.assertEqual(publish.call_args_list[1].args, (fresh, "new-head", capsule["basis"], turn))
        self.assertEqual(result["gm"], turn["gm"])
        self.assertEqual(emit.call_args.args[0]["mode"], "fold_retry")

    def test_actual_git_lease_rejects_moved_fold_then_rechecks(self):
        from rpg_engine import scene_host as host, overlay
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "game"
            root.mkdir()
            host.git(root, "init", "-b", "game-state/shiki")
            host.git(root, "config", "user.email", "test@example.invalid")
            host.git(root, "config", "user.name", "NPR test")
            path = root / host.TURN
            path.parent.mkdir(parents=True)
            prior = {"id": "s01.text.001", "gm": "Первый"}
            raw = (json.dumps(prior, ensure_ascii=False) + "\n").encode()
            path.write_bytes(raw)
            host.git(root, "add", ".")
            host.git(root, "commit", "-m", "initial")
            old = host.git(root, "rev-parse", "HEAD").decode().strip()
            remote = Path(folder) / "remote"
            host.git(root, "clone", "--bare", str(root), str(remote))
            host.git(root, "remote", "add", "origin", str(remote))
            (root / "fold.txt").write_text("new derived projection", encoding="utf-8")
            host.git(root, "add", "fold.txt")
            host.git(root, "commit", "-m", "fold")
            moved = host.git(root, "rev-parse", "HEAD").decode().strip()
            host.git(root, "push", "origin", "HEAD:" + host.REF)
            turn = {"id": "s01.text.002", "review": {"predecessor": prior["id"]}, "gm": "Второй"}
            with host.snapshot(root, old) as stale:
                with self.assertRaises(host.FoldAdvanced) as error:
                    host.publish(stale, old, overlay.blob_sha(raw), turn, allow_fold_advance=True)
                self.assertEqual(error.exception.head, moved)
            with host.snapshot(root, moved) as fresh:
                saved = host.publish(fresh, moved, overlay.blob_sha(raw), turn)
                self.assertEqual(saved["gm"], "Второй")
            with host.snapshot(root, moved) as stale:
                with self.assertRaises(host.Conflict):
                    host.publish(stale, moved, overlay.blob_sha(raw),
                                 {**turn, "gm": "Чужая версия"}, allow_fold_advance=True)

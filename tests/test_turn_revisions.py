"""One turn number can have distinct submissions, scenes and projections."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rpg_engine import agent_memory, dream_keeper, episode, history_access as versions, hot, scene_gate
from rpg_engine.agent_api import sha_text
from rpg_engine.writer_memory import corrections
from tests.test_turn_agents import OLD, NEW, PREVIOUS, GM, fact, write


class RevisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = self.root / "recovery/RETRACTED_TURNS.json"
        self.path = self.root / "recovery/TURN.json"
        self.turn = {"id": NEW, "gm": GM, "d": {}, "at": "0028-09-16T15:02:01",
                     "place": "Кабинет", "player": "Слушаю.", "line": "Слова Нори.", "kind": "play"}
        self.new = {**self.turn, "gm": GM.replace("пока", "всё ещё")}
        write(self.path, self.turn)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args]).decode().strip()
        git("init", "--quiet")
        git("add", "recovery/TURN.json")
        git("-c", "user.name=Test", "-c", "user.email=npr@example.invalid", "commit", "-qm", "Submitted")
        self.commit = git("rev-parse", "HEAD")

    def test_exact_retraction_repairs_confused_hash_without_mutating_sources(self):
        old = {"versions": {NEW: [sha_text(GM)], OLD: ["a"*64]}, "decision": "Уточнение."}
        write(self.ledger, old)
        before = self.ledger.read_bytes()
        proposal = versions.retraction_ledger(self.root, self.commit, NEW)
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(proposal["decision"], old["decision"])
        self.assertEqual(proposal["versions"][OLD], old["versions"][OLD])
        self.assertEqual(proposal["versions"][NEW], [versions.turn_digest(self.turn)])
        write(self.ledger, proposal)
        self.assertEqual(proposal, versions.retraction_ledger(self.root, self.commit, NEW))
        index = versions.retracted_versions(self.root)
        self.assertTrue(versions.is_retracted(self.turn, index))
        self.assertTrue(versions.is_retracted(versions.journal_row(self.turn), index))
        self.assertFalse(versions.is_retracted(self.new, index))
        for rev, ident in ((self.commit, OLD), ("HEAD", NEW)):
            with self.assertRaises(ValueError):
                versions.retraction_ledger(self.root, rev, ident)

    def test_compact_log_cannot_revive_a_withdrawn_scene(self):
        write(self.ledger, versions.retraction_ledger(self.root, self.commit, NEW))
        earlier = {**self.turn, "id": OLD, "gm": PREVIOUS}
        log = self.root / "archive/session-046-turns.jsonl"
        log.parent.mkdir()
        log.write_text("\n".join(json.dumps(versions.journal_row(x)) for x in (earlier, self.turn))+"\n")
        fallback = self.root / "archive/turns/s46" / (NEW + ".md")
        fallback.parent.mkdir(parents=True)
        fallback.write_text(f"# Ход \"{NEW}\"\n## Ведущий\n{GM}".replace('"', chr(96)))
        ep = episode.Episode(self.root, {"cursor": NEW}, {})
        self.assertEqual(list(ep.recent), [OLD])
        with self.assertRaises(ValueError):
            ep.scene(NEW)
        self.assertNotIn(NEW, dream_keeper.primary(self.root))
        write(self.root / "recovery/HOT.json", {"session": 46})
        self.assertNotIn(NEW, [r["id"] for r in scene_gate.played_turns(self.root)[1]])
        write(self.path, self.new)
        hot._append_log(self.root, 46, [self.new])
        self.assertEqual(episode.Episode(self.root, {"cursor": NEW}, {}).scene(NEW), self.new["gm"])

    def test_missing_turn_in_a_real_commit_never_produces_a_ledger(self):
        git = ["git", "-C", str(self.root)]
        subprocess.check_call(git + ["rm", "-q", "recovery/TURN.json"])
        subprocess.check_call(git + ["-c", "user.name=Test", "-c", "user.email=npr@example.invalid",
                                      "commit", "-qm", "No turn"])
        rev = subprocess.check_output(git + ["rev-parse", "HEAD"]).decode().strip()
        with self.assertRaisesRegex(ValueError, "readable TURN"):
            versions.retraction_ledger(self.root, rev, NEW)
        self.assertFalse(self.ledger.exists())

    def test_identical_text_different_mechanics_retains_the_accepted_turn(self):
        write(self.ledger, versions.retraction_ledger(self.root, self.commit, NEW))
        accepted = {**self.turn, "d": {"scene": {"present": ["nori"]}}}
        hot._append_log(self.root, 46, [{**accepted, "_always": []}],
                        submitted={NEW: versions.turn_digest(accepted)})
        row = next(episode.journal(self.root, 46))
        self.assertEqual(row["source_turn_sha256"], versions.turn_digest(accepted))
        self.assertFalse(versions.is_retracted(row, versions.retracted_versions(self.root)))

    def test_semantic_correction_is_version_bound_and_does_not_replace_text(self):
        wrong, right = [fact("action", x, NEW) for x in ("Прочтение А", "Прочтение Б")]
        layer = agent_memory.pack(self.turn, [wrong, right], {})
        agent_memory.record(self.root, 46, [{**self.turn, "agent_memory": layer}])
        def candidates(local):
            return agent_memory.candidates(self.root, set(), {NEW}, local, cursor=NEW)
        with patch.object(agent_memory, "superseded",
                          return_value={(NEW, sha_text(GM), versions.turn_digest(wrong))}):
            self.assertEqual([x["text"] for x in candidates({})], [right["text"]])
            self.assertEqual(candidates({NEW: self.new}), [])
            self.assertEqual(dream_keeper.build(self.root, 46)["unresolved"][0]["reason"], "corrected_reading")
        agent_memory.record(self.root, 46, [self.new])
        self.assertEqual(candidates({}), [])
        self.assertEqual(json.loads(self.path.read_text())["gm"], GM)

    def test_pending_memory_survives_the_next_turn_and_session_review(self):
        flagged = {**self.turn, "id": OLD, "review": {"memory_pending": True}}
        hot._append_log(self.root, 46, [flagged, self.turn])
        self.assertEqual(dream_keeper.build(self.root, 46)["memory_pending"], [OLD])
        self.assertEqual(dream_keeper.build(self.root, 47)["memory_pending"], [])
        hot._append_log(self.root, 46, [{**flagged, "review": {}}])
        self.assertEqual(dream_keeper.build(self.root, 46)["memory_pending"], [])

    def test_plain_replay_preserves_verified_memory_until_amended(self):
        row = fact("action", "Нори у стола.", NEW)
        saved = {**self.turn, "agent_memory": agent_memory.pack(self.turn, [row], {})}
        agent_memory.record(self.root, 46, [saved])
        agent_memory.record(self.root, 46, [self.turn])
        for local in ({}, {NEW: self.turn}):
            hits = agent_memory.candidates(self.root, {"nori"}, set(), local, cursor=NEW)
            self.assertEqual([hit["text"] for hit in hits], [row["text"]])
        agent_memory.record(self.root, 46, [{**self.turn, "amend": True}])
        self.assertFalse(agent_memory.candidates(self.root, {"nori"}, set(), {}, cursor=NEW))

    def test_corrections_are_scoped_by_subject_and_cursor(self):
        self.assertEqual(corrections(OLD, ["itachi"], "Перечень", []), [])
        self.assertFalse(any("отказа не было" in x for x in corrections("s47.text.025", [], "Итачи", [])))
        self.assertTrue(any("отказа не было" in x for x in corrections("s47.text.026", [], "Итачи", [])))
        self.assertEqual(corrections("s47.text.039", ["nori"], "Ужин", []), [])
        self.assertTrue(any("только Юи" in x for x in corrections("s47.text.039", [], "", ["s47.text.038"])))

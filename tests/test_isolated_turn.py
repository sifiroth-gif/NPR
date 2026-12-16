"""Transport, isolation and admission only. Model responses are fixed protocol fixtures."""
import copy
import hashlib
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from rpg_engine import (authorial, deepseek_bridge as ds, hot, isolated, narrative,
                        nextpack, overlay, scene_host, scene_inbox, scene_mcp, scene_pipeline)
from rpg_engine.scene_host import git
from test_hot import base
from test_reactions import opening

AT = "0028-09-16T15:02:00"
END = "0028-09-16T15:02:01"
OLD, NEW, PAST = "s46.text.073", "s46.text.074", "s24.text.018"
PLAYER = "  #киваю#\n"
GM = "**16 сентября 1305 года · 15:02**\n\n*Место.*\n\nШики кивнул.\n\n**Ход Шики.**"
PREV = "**16 сентября 1305 года**\n\n*Место.*\n\nBEGIN\n\n***\n\nEND\n\n**Ход Шики.**"
HISTORY = '<text color="secondary" size="xs">10 ноября 1287 года</text>\n\nRELATION\n\n**Ход Шики.**'


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(raw)
    return overlay.blob_sha(raw)


def archive(root, ident, gm):
    path = root / "archive/turns" / ident.split(".")[0] / (ident + ".md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Ход \x60{ident}\x60\n\n## Игрок\nPRIVATE_PLAYER\n\n## Ведущий\n"
                    + gm + "\n", encoding="utf-8")
    return path


def fixture(root):
    recovery = root / "recovery"
    world = base()
    world.update(session=46, cursor={"id": OLD, "seq": 73, "at": AT, "place": "Место"},
                 scene={"present": ["nori"], "as_of": OLD}, shiki={"body": "BODY"},
                 last={"id": OLD, "player": "x", "gm": PREV})
    write(recovery / "HOT.json", world)
    write(recovery / "GM_ONLY.json", {"offscreen": {"truth": {"key": "TRUTH_ONLY"}},
                                      "psyche": {"nori": {"motives": "PSYCHE_ONLY"}}})
    write(recovery / "GM_BRIEF.json", {"cursor": {"id": OLD}})
    write(root / "memory/npc/nori.md", {"wants": "CARD_ONLY"})
    archive(root, OLD, PREV)
    archive(root, PAST, "PRIVATE_OOC\n\n" + HISTORY)
    sha = write(recovery / "TURN.json", {"id": OLD, "gm": PREV, "place": "Место", "at": AT})
    nxt = {"schema": "npr-next/1", "cursor": OLD, "next_id": NEW, "turn_file": sha,
           "place": "Место", "present": {"nori": {"name": "Нори", "will": "WILL_ONLY"}},
           "secret": "NEXT_ONLY", "source_routes": {"turns": {PAST: "x"}},
           "directives": {"standing": ["RULE_ONLY"], "standing_ids": ["dir_1"], "recent": ["RULE_ONLY"]},
           "scene_context": {"as_of": OLD, "shiki": {"body": "BODY", "other": "PRIVATE_VALUE"}},
           "lag": {"at": AT, "recorded_turn": OLD, "dice_for": NEW}, "dice": [1, 2, 3]}
    write(recovery / "NEXT.json", nxt)
    return nxt


def decision():
    return {"at": END, "place": "Место", "d": {"scene": {"present": ["nori"], "positions": "P"}},
            "decision": {"result": "result", "change": "change", "acts": ["act"],
                         "cause": "CAUSE_ONLY", "interventions": [], "disclosures": []},
            "visible": {"setting": "visible", "shiki": "STATE", "senses": "eyes",
                        "people": [{"name": "Нори", "portrayal": "voice", "relationship": "relation",
                                    "knowledge_limit": "limited", "sources": [PAST]}],
                        "boundary": "STOP", "history": []},
            "focus": "embodied", "classic": "L3", "collaborate": True}


def keeper():
    return {"line": "line", "situation": "situation", "pressure": "pressure",
            "states": {"nori": "state"}, "evidence": {},
            "coverage": {"mode": "semantic-v1", "review": {"faithful": True, "no_new_choices": True,
                                                           "reason": "ok"},
                         "units": [{"source": "киваю", "kind": "action", "meaning": "кивок",
                                    "evidence": "Шики кивнул.", "outcome": "done"}]}}


class HybridEpisodePointers(unittest.TestCase):
    def test_confirmed_whole_episode_routes_and_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nxt = fixture(root)
            previous = "s46.text.072"
            archive(root, previous, GM)
            (root / "archive").mkdir(exist_ok=True)
            (root / "archive/session-046-turns.jsonl").write_text(
                json.dumps({"id": previous, "gm": GM, "place": "Место"}, ensure_ascii=False) + "\n",
                encoding="utf-8")
            last = {"id": OLD, "gm": PREV, "place": "Место"}
            nxt["fold_errors"] = []
            nextpack._attach_episode_sources(root, nxt, last)
            rows = nxt["scene_context"]["episode_sources"]
            self.assertEqual([r["id"] for r in rows], [previous, OLD])
            self.assertTrue(all((root / r["path"]).is_file() for r in rows))
            self.assertNotIn("BEGIN", json.dumps(rows, ensure_ascii=False))
            blocked = copy.deepcopy(nxt)
            blocked["scene_context"].pop("episode_sources")
            blocked["fold_errors"] = ["blocked"]
            nextpack._attach_episode_sources(root, blocked, last)
            self.assertNotIn("episode_sources", blocked["scene_context"])
            crowded = copy.deepcopy(nxt)
            crowded["scene_context"].pop("episode_sources")
            crowded["padding"] = "x" * nextpack.TARGET_BYTES
            nextpack._attach_episode_sources(root, crowded, last)
            self.assertNotIn("episode_sources", crowded["scene_context"])


class Models:
    def __init__(self):
        self.calls = []
        self.a, self.k = decision(), keeper()

    def __call__(self, role, prompt, data):
        self.calls.append((role, prompt, copy.deepcopy(data)))
        return GM if role == "writer" else json.dumps(self.a if role == "arbiter" else self.k)

    def deepseek(self, system, data, **kwargs):
        self.calls.append(("coauthor", system, json.loads(data)))
        return "OPTIONAL_PROPOSAL", {"total_tokens": 1}


class StateCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.nxt = fixture(self.root)
        self.model = Models()

    def play(self, **kwargs):
        return isolated.Context(self.root).play(PLAYER, self.model, transport=self.model.deepseek, **kwargs)

    def replace_next(self, **changes):
        self.nxt.update(changes)
        write(self.root / "recovery/NEXT.json", self.nxt)


@unittest.skipUnless(shutil.which("node"), "JS PLAYER_GATE")
class PipelineTests(StateCase):
    def test_isolation_ordinary_next_complete_sources_and_unchanged_input(self):
        before = (self.root / hot.TURN_PATH).read_bytes()
        out = self.play(new_chat=True)
        self.assertEqual([x[0] for x in self.model.calls], ["arbiter", "coauthor", "writer", "keeper"])
        a, ds_call, w, k = [x[2] for x in self.model.calls]
        self.assertEqual(a["next"]["directives"]["standing"], {"dir_1": "RULE_ONLY"})
        self.assertIn("PSYCHE_ONLY", str(a))
        self.assertIn("CARD_ONLY", str(a))
        for value in (w, ds_call):
            self.assertEqual(value["context"]["episode"][OLD], PREV)
            self.assertEqual(value["context"]["history"][PAST], HISTORY)
            self.assertEqual(value["context"]["continuity"], {"body": "BODY"})
            self.assertIn("## L3", value["literary_material"]["excerpt"])
            self.assertEqual(value["player"], PLAYER)
        for marker in ("PRIVATE_", "NEXT_ONLY", "CAUSE_ONLY", "WILL_ONLY", "RULE_ONLY",
                       "PSYCHE_ONLY", "TRUTH_ONLY", "CARD_ONLY", "dice", "turn_file", "GM_ONLY"):
            self.assertNotIn(marker, str([w, ds_call, k]))
        self.assertIn("OPTIONAL_PROPOSAL", str(w))
        self.assertNotIn("OPTIONAL_PROPOSAL", str(k))
        self.assertNotIn("literary_material", k)
        self.assertEqual(k["gm"], GM)
        self.assertEqual((out["chat"], out["gm"], out["player"]), ("new", GM, PLAYER))
        self.assertEqual(out["d"]["cast"]["nori"]["state"], "state")
        self.assertNotIn("narrative", out)
        self.assertEqual(before, (self.root / hot.TURN_PATH).read_bytes())

    def test_arbiter_lookup_only_once_and_memory_kept_private(self):
        def ask(role, prompt, packet):
            if role == "arbiter" and "additional" not in packet:
                return json.dumps({"lookup": {"truth": ["key"], "turns": [PAST]}})
            if role == "arbiter":
                self.assertIn("TRUTH_ONLY", str(packet["additional"]))
            else:
                self.assertNotIn("TRUTH_ONLY", str(packet))
            return self.model(role, prompt, packet)
        self.model.a["collaborate"] = False
        isolated.Context(self.root).play(PLAYER, ask)
        self.assertEqual([x[0] for x in self.model.calls], ["arbiter", "writer", "keeper"])

    def test_ooc_preamble_is_kept_only_for_arbitration_gate_and_record(self):
        raw = "Вне игры: PRIVATE_NOTE\nПо игре: " + PLAYER
        out = isolated.Context(self.root).play(raw, self.model, transport=self.model.deepseek)
        self.assertEqual(out["player"], raw)
        self.assertEqual(self.model.calls[0][2]["player"], raw)
        for _, _, payload in self.model.calls[1:3]:
            self.assertEqual(payload["player"], PLAYER.lstrip())
        self.assertEqual(self.model.calls[-1][2]["player"], raw)

    def test_errors_before_models_or_before_writer(self):
        for bad in ({"state_errors": ["failed"]}, {"fold_errors": ["failed"]},
                    {"lag_status": {"write_allowed": False}}, {"turn_file": "d" * 40}):
            self.nxt = fixture(self.root)
            self.replace_next(**bad)
            with self.assertRaises(ValueError):
                self.play()
        self.assertFalse(self.model.calls)
        fixture(self.root)
        for key in ("hides", "will", "private"):
            self.model.a = decision()
            self.model.a["visible"]["people"][0][key] = "forbidden"
            with self.assertRaises(ValueError):
                self.play()
        self.model.a = decision()
        self.model.a["visible"]["history"] = [NEW]
        with self.assertRaises(ValueError):
            self.play()
        self.assertEqual({row[0] for row in self.model.calls}, {"arbiter"})

    def test_coauthor_failure_does_not_substitute_or_publish(self):
        with self.assertRaises(TimeoutError):
            isolated.Context(self.root).play(PLAYER, self.model, transport=unavailable)
        self.assertEqual(len(self.model.calls), 1)
        self.play(mode="off")
        self.assertNotIn("coauthor", [x[0] for x in self.model.calls])

    def test_gate_keeper_and_reaction_window(self):
        self.model.k["coverage"]["units"][0]["source"] = "different"
        with self.assertRaisesRegex(ValueError, "барьер"):
            self.play()
        self.model.k = dict(keeper(), d={"chakra": {"set": 1}})
        with self.assertRaisesRegex(ValueError, "структуру"):
            self.play()
        self.model.k = keeper()
        self.replace_next(reaction_window={**opening(), "id": OLD})
        with self.assertRaisesRegex(ValueError, "REACTION_WINDOW"):
            self.play()

    def test_open_before_impact_and_no_raw_mechanics(self):
        attack = {**opening(), "id": NEW}
        self.model.a["d"]["fight"] = {"start": {"id": "test"},
                                       "foes": {"enemy": {"name": "Enemy", "rank": "jonin"}},
                                       "reaction": {"open": attack}}
        turn = self.play()
        self.assertEqual(turn["d"]["fight"]["reaction"]["open"], attack)
        w = self.model.calls[2][2]
        self.assertIn("Референс 6", w["literary_material"]["sample"])
        self.assertNotIn("taijutsu", str(w["resolved"]))
        self.assertEqual(w["context"]["before_impact"]["window"], attack["window"])
        self.assertEqual(w["context"]["before_impact"]["threats"], [a["threat"] for a in attack["attacks"]])
        self.assertNotIn("skill", w["context"]["before_impact"])
        self.model.a["d"]["fight"]["wounds"] = [{"who": "shiki", "what": "x"}]
        with self.assertRaises(ValueError):
            self.play()

    def test_archive_journal_fallback_latest_revision_and_ooc(self):
        (self.root / "archive/turns/s24" / (PAST + ".md")).unlink()
        path = self.root / "archive/session-024-turns.jsonl"
        path.write_text("\n".join(json.dumps({"id": PAST, "gm": gm, "place": "old"})
                                  for gm in (PREV, "PRIVATE_OOC\n" + HISTORY)))
        self.play()
        self.assertEqual(self.model.calls[2][2]["context"]["history"][PAST], HISTORY)
        path.write_text(json.dumps({"id": PAST, "gm": HISTORY, "kind": "ooc"}))
        with self.assertRaisesRegex(ValueError, "Non-scene"):
            self.play()

    def test_keeper_quotes_only_predeclared_evidence(self):
        turn = {"d": {"scene": {}, "news_delivered": [{"id": "test", "channel": "visible"}],
                      "cognition": {"nori": {"affect": "none"}}}}
        packet = {"turn": turn, "allowed_states": ["nori"]}
        report = keeper()
        with self.assertRaisesRegex(ValueError, "news/test"):
            scene_pipeline._apply_keeper(packet, report, GM, historical=False)
        report["evidence"] = {"news/test": "Шики кивнул.", "stimulus/nori": "кивнул."}
        saved, _, _ = scene_pipeline._apply_keeper(packet, report, GM, historical=False)
        self.assertEqual(saved["turn"]["d"]["news_delivered"][0]["quote"], "Шики кивнул.")
        self.assertEqual(saved["turn"]["d"]["cognition"]["nori"]["stimulus"], "кивнул.")
        self.assertNotIn("quote", turn["d"]["news_delivered"][0])

    def test_chapter_pin_and_private_plan(self):
        plan = {"schema": "npr-narrative-plan/1", "id": "story", "after": OLD,
                "start": AT, "truth": "CHAPTER_SECRET", "sources": {"anchor": OLD},
                "actors": {"nori": {}}, "signals": {}, "events": []}
        for i in range(1, 4):
            plan["events"].append({"id": f"e0{i}", "actor": "nori", "at": END if i == 1 else "0029-01-01T00:00:00",
                                   "terminal": i > 1, "needs": [] if i == 1 else ["e01"],
                                   "blocks": [], "change": "hidden", "clues": []})
        path = self.root / "test.GM_ONLY.json"
        sha = write(path, plan)
        source = {"repo": "sifiroth-gif/NPR", "ref": "b" * 40, "path": path.name, "blob": sha,
                  "digest": hashlib.sha256(path.read_bytes()).hexdigest()}
        entry = {"schema": narrative.SCHEMA, "id": "story", "after": OLD, "source": source}
        write(self.root / narrative.PATH, entry)
        self.replace_next(narrative=narrative.context(entry, None, OLD))
        turn = self.play()
        self.assertEqual(turn["narrative"]["marks"], [{"id": "e01", "at": END}])
        self.assertNotIn("CHAPTER_SECRET", str(self.model.calls[1:]))
        write(path, dict(plan, truth="amended"))
        with self.assertRaisesRegex(ValueError, "pinned story"):
            self.play()


def unavailable(*args, **kwargs):
    raise TimeoutError()


class AdviceTests(StateCase):
    def test_binding_request_revision_and_historical_headers(self):
        self.assertEqual(authorial.published_scene("OOC\n<caption>1305</caption>\n**Ход Шики.**"),
                         "<caption>1305</caption>\n**Ход Шики.**")
        keys = {ds.episode_advice(sha, {"player": player}, transport=self.model.deepseek)["binding"]
                for sha in ("1"*40, "2"*40) for player in ("a", "a ")}
        self.assertEqual(len(keys), 4)
        req = ds.prepare(self.root, "shiki: " + OLD)
        self.assertEqual(req["visible"][PAST], HISTORY)
        with patch.object(ds, "complete", return_value=("advice", {})):
            receipt = ds.generate(req)
        write(self.root / ds.SIDE, receipt)
        self.assertIsNotNone(ds.advice_for_pack(self.root, self.nxt))
        self.assertIsNone(ds.prepare(self.root, "shiki: " + OLD))
        data = {"id": OLD, "gm": PREV, "amend": True}
        self.replace_next(turn_file=write(self.root / hot.TURN_PATH, data))
        self.assertIsNone(ds.advice_for_pack(self.root, self.nxt))
        self.assertIsNotNone(ds.prepare(self.root, "shiki: " + OLD))
        self.assertIsNone(ds.advice_for_pack(self.root, dict(self.nxt, cursor=NEW)))

    def test_post_fold_worker_attaches_only_matching_advice_without_displacing_facts(self):
        req = ds.prepare(self.root, "shiki: " + OLD)
        with patch.object(ds, "complete", return_value=("advice", {})):
            receipt = ds.generate(req)
        path = self.root / "receipt.json"
        write(path, receipt)
        args = ["bridge", "publish-check", "--state", str(self.root), "--receipt", str(path), "--attach-next"]
        with patch.object(sys, "argv", args):
            self.assertEqual(ds.main(), 0)
            pack = json.loads((self.root / nextpack.PATH).read_text())
            self.assertEqual(pack.pop("deepseek_advice")["advice"], "advice")
            self.assertEqual(pack, self.nxt)
            with patch.object(nextpack, "TARGET_BYTES", 1):
                self.assertFalse(nextpack.attach_advice(pack, ds.advice_for_pack(self.root, pack, receipt=receipt)))
            self.assertEqual(pack, self.nxt)
            self.replace_next(turn_file=write(self.root / hot.TURN_PATH, {"id": OLD, "amend": True}))
            self.assertEqual(ds.main(), 1)
            self.assertNotIn("deepseek_advice", json.loads((self.root / nextpack.PATH).read_text()))

    def test_normal_next_then_blocked_and_changed_source(self):
        req = ds.prepare(self.root, "shiki: " + OLD)
        with patch.object(ds, "complete", return_value=("ok", {})):
            write(self.root / ds.SIDE, ds.generate(req))
        with patch.object(nextpack, "build", return_value=copy.deepcopy(dict(self.nxt, fold_errors=[]))):
            pack = nextpack.write(self.root, {}, {}, {})
        self.assertEqual(pack["deepseek_advice"]["turn_sha"], self.nxt["turn_file"])
        archive(self.root, PAST, HISTORY + "changed")
        self.assertIsNone(ds.advice_for_pack(self.root, self.nxt))
        nextpack.write_blocked(self.root, OLD, ["x"], rule="stop")
        self.assertNotIn("deepseek_advice", json.loads((self.root / nextpack.PATH).read_text()))


def server(test, handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return srv, "http://127.0.0.1:" + str(srv.server_port)


@unittest.skipUnless(shutil.which("node") and shutil.which("git"), "Needs Node and Git")
class HostTests(StateCase):
    def setUp(self):
        super().setUp()
        # The remote in every test is a temporary local bare repository.
        self.remote = self.root / "remote.git"
        git(self.root, "init", "-q", "--initial-branch=game-state/shiki")
        git(self.root, "config", "user.name", "test")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")
        git(self.root, "init", "--bare", "-q", str(self.remote))
        git(self.root, "remote", "add", "origin", str(self.remote))
        git(self.root, "push", "-q", "origin", scene_host.REF)
        self.sha = self.nxt["turn_file"]
        revision = patch.object(scene_host, "code_revision", return_value=b"stable")
        revision.start()
        self.addCleanup(revision.stop)
        self.host = scene_host.Host(self.root, ask=self.model, transport=self.model.deepseek,
                                    publish_enabled=True)

    def test_technical_requests_rejected_before_billing(self):
        for text in ("NPR100", "Вне игры: обсуждение", "OOC: stop"):
            with self.assertRaises(ValueError):
                self.host.play(text, self.sha, True)
        self.assertFalse(self.model.calls)

    def test_git_cas_lag_and_same_input_stale(self):
        result = self.host.play(PLAYER, self.sha, True)
        self.assertEqual(result["gm"], GM)
        with self.assertRaises(scene_host.Conflict):
            self.host.play(PLAYER, self.sha, True)
        head = scene_host._fetch(self.root)
        self.assertEqual(git(self.root, "diff", "--name-only", "HEAD", head).decode().strip(), hot.TURN_PATH)
        with scene_host.snapshot(self.root, head) as root:
            ctx = isolated.Context(root, receipts=lambda *args: scene_host._chain(root, head, *args))
            self.assertEqual(ctx.nxt["cursor"], NEW)
            self.assertEqual(ctx.nxt["lag_status"]["status"], "projected")
            self.assertEqual(ctx.episode.recent[NEW], GM)
            self.assertNotIn("present", ctx.nxt)
        self.assertEqual(self.host.cursor()["content_sha"], result["content_sha"])
        self.assertEqual(overlay.blob_sha((self.root / hot.TURN_PATH).read_bytes()), self.sha)

    def test_race_and_already_written(self):
        head = scene_host._fetch(self.root)
        turn = self.play()
        with scene_host.snapshot(self.root, head) as root:
            saved = scene_host.publish(root, head, self.sha, turn)
        with scene_host.snapshot(self.root, head) as root:
            self.assertEqual(scene_host.publish(root, head, self.sha, turn), saved)
        with scene_host.snapshot(self.root, head) as root:
            with self.assertRaises(scene_host.Conflict):
                scene_host.publish(root, head, self.sha, dict(turn, gm="concurrent"))
        self.assertEqual(self.host.cursor()["content_sha"], saved["content_sha"])

    def test_invalid_keeper_no_publication(self):
        self.model.k["states"] = {"enemy": "not present"}
        with self.assertRaises(ValueError):
            self.host.play(PLAYER, self.sha, False)
        self.assertEqual(self.host.cursor()["content_sha"], self.sha)

    def test_inbox_atomic_publication_duplicate_stale_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            box = scene_inbox.Inbox(self.host, folder)
            def result():
                return json.loads(box.result.read_text(encoding="utf-8"))
            start = result()
            self.assertEqual(start["status"], "ready")
            req = {"ticket": start["ticket"], "player": PLAYER, "new_chat": True,
                   "expected_sha": start["content_sha"]}
            box.request.write_text("{", encoding="utf-8")
            self.assertFalse(box.poll())
            write(box.request, dict(req, endpoint="forbidden"))
            self.assertFalse(box.poll())
            self.assertFalse(self.model.calls)
            write(box.request, req)
            self.assertTrue(box.poll())
            saved = result()
            self.assertEqual((saved["status"], saved["reply_to"], saved["gm"]), ("saved", req["ticket"], GM))
            self.assertEqual(self.host.cursor()["content_sha"], saved["content_sha"])
            self.assertFalse(box.poll())
            write(box.request, dict(req, ticket=saved["ticket"]))
            self.assertTrue(box.poll())
            self.assertEqual(result()["status"], "conflict")
            self.assertNotIn("gm", result())
            count = len(self.model.calls)
            self.assertFalse(scene_inbox.Inbox(self.host, folder).poll())
            self.assertEqual(len(self.model.calls), count)

    def test_inbox_rejection_no_draft_or_state_write(self):
        with self.assertRaises(ValueError):
            scene_inbox.Inbox(self.host, self.root)
        with tempfile.TemporaryDirectory() as folder:
            box = scene_inbox.Inbox(self.host, folder)
            self.model.k["states"] = {"enemy": "not present"}
            write(box.request, {"ticket": box.ticket, "player": PLAYER,
                                "new_chat": True, "expected_sha": self.sha})
            self.assertTrue(box.poll())
            out = json.loads(box.result.read_text(encoding="utf-8"))
            self.assertEqual(out["status"], "failed")
            self.assertNotIn("gm", out)
            self.assertNotIn("PRIVATE", str(out))
            self.assertFalse(box.poll())
            self.assertEqual(self.host.cursor()["content_sha"], self.sha)

    def test_mcp_fresh_http_requests_to_git_including_idempotent_resubmit(self):
        model = self.model
        messages = []

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages.append(req)
                system, user = req["messages"]
                content = model(req["model"], system["content"], json.loads(user["content"]))
                response = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())

        _, base_url = server(self, Gateway)
        self.host.ask = scene_pipeline.FreshChat(base_url + "/v1/chat/completions",
                                                "writer", "keeper", arbiter_model="arbiter")
        srv, url = server(self, scene_mcp.Handler)
        srv.jobs = scene_mcp.Jobs(self.host)
        self.addCleanup(srv.jobs.close)

        def rpc(method, **params):
            data = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            req = urllib.request.Request(url + "/mcp", data=json.dumps(data).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as result:
                return json.load(result)["result"]

        def call(name, **args):
            return json.loads(rpc("tools/call", name=name, arguments=args)["content"][0]["text"])

        self.assertIn("tools", rpc("initialize", protocolVersion="2025-11-25")["capabilities"])
        self.assertEqual(len(rpc("tools/list")["tools"]), 3)
        args = {"player": PLAYER, "new_chat": True, "expected_sha": call("npr_cursor")["content_sha"]}
        job = call("npr_turn", **args)
        self.assertNotIn("gm", job)
        self.assertEqual(job, call("npr_turn", **args))
        result = call("npr_result", job=job["job"])
        self.assertEqual(result["status"], "saved")
        self.assertEqual(result["gm"], GM)
        self.assertEqual([msg["model"] for msg in messages], ["arbiter", "writer", "keeper"])
        for request in messages:
            self.assertEqual([m["role"] for m in request["messages"]], ["system", "user"])
            self.assertTrue(set(request) <= {"model", "stream", "messages", "response_format"})
        self.assertNotIn("PSYCHE_ONLY", str(messages[1:]))
        self.assertEqual(result["content_sha"], call("npr_cursor")["content_sha"])
        self.host.publish_enabled = False
        self.assertEqual(len(rpc("tools/list")["tools"]), 1)
        self.assertTrue(rpc("tools/call", name="npr_turn", arguments=args)["isError"])

"""CLI and single-owner host for isolated NPR turns. Default: offline, read only."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import hot, meaning, overlay, player_gate
from .isolated import Context
from .scene_pipeline import FreshChat, ROOT, _require

REF = "refs/heads/game-state/shiki"
TURN = hot.TURN_PATH
SHA = re.compile("[0-9a-f]{40}")


class Conflict(Exception):
    """The snapshot changed. Never rebase a decision onto a different turn."""


def git(repo, *args, data=None, timeout=120):
    return subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True,
                          timeout=timeout, check=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout


def _fetch(repo):
    git(repo, "fetch", "--no-tags", "origin", REF)
    return git(repo, "rev-parse", "FETCH_HEAD").decode().strip()


def _turn(repo, commit):
    return git(repo, "show", commit + ":" + TURN)


def _chain(repo, head, cursor, expected):
    """Only Git-confirmed blobs since the fold. Missing history requires a deeper clone."""
    commits = git(repo, "log", "--first-parent", "--format=%H", head, "--", TURN).decode().splitlines()
    rows = []
    for commit in commits:
        raw = _turn(repo, commit)
        turn, sha = json.loads(raw), overlay.blob_sha(raw)
        if turn["id"] == cursor:
            if not any(r["sha"] == expected for r in rows) and sha != expected:
                raise Conflict("Amended predecessor")
            return rows[::-1]
        if hot.turn_number(turn["id"]) < hot.turn_number(cursor) or turn.get("amend"):
            break
        rows.append({"turn": turn, "sha": sha})
    raise Conflict("Incomplete or amended history")


@contextlib.contextmanager
def snapshot(repo, head):
    """The user's index and worktree never serve as the publishing index."""
    with tempfile.TemporaryDirectory(prefix="npr-scene-") as folder:
        root = Path(folder) / "snapshot"
        git(repo, "worktree", "add", "--detach", "--quiet", str(root), head)
        try:
            if b"120000 " in git(root, "ls-files", "-s"):
                raise ValueError("Symlinks not supported in state")
            yield root
        finally:
            git(repo, "worktree", "remove", "--force", str(root))


def publish(root, head, expected, turn):
    """Commit a single file, conditional on both the base tree and the TURN blob.

    A normal child of head is the only allowed update. The lease detects even
    a concurrent rewind. On uncertain transport read back once, never push twice.
    """
    raw = _turn(root, head)
    _require(overlay.blob_sha(raw) == expected
             and json.loads(raw)["id"] == turn["review"]["predecessor"], "Stale TURN")
    content = (json.dumps(turn, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    oid = git(root, "hash-object", "-w", "--stdin", data=content).decode().strip()
    _require(oid == overlay.blob_sha(content), "Blob mismatch")
    git(root, "update-index", "--cacheinfo", "100644", oid, TURN)
    tree = git(root, "write-tree").decode().strip()
    _require(git(root, "diff", "--name-only", head, tree).decode().splitlines() == [TURN],
             "Unexpected staged changes")
    commit = git(root, "commit-tree", tree, "-p", head, "-m", "shiki: " + turn["id"]).decode().strip()
    _require(git(root, "rev-parse", commit + "^").decode().strip() == head, "Invalid parent")
    try:
        git(root, "push", "--force-with-lease=" + REF + ":" + head, "origin", commit + ":" + REF)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        current = _turn(root, _fetch(root))
        decision = overlay.cas_decision(expected, current, turn)
        if decision["status"] != "already_written":
            raise Conflict("Publication unconfirmed or concurrent edit") from exc
        oid = decision["sha"]
    return {"id": turn["id"], "content_sha": oid, "gm": turn["gm"]}


def code_revision():
    paths = ["rpg_engine", "campaigns/shiki", "skills/dark-literary-gm", "docs/REACTION_WINDOWS.md"]
    _require(not git(ROOT, "status", "--porcelain", "--", *paths).strip(),
             "Use a clean engine checkout")
    return git(ROOT, "rev-parse", "HEAD").strip()


class Host:
    def __init__(self, state, *, pins=None, supplement=None, mode="episode", ask=None,
                 transport=None, publish_enabled=False):
        self.repo, self.pins = Path(state).resolve(), pins
        self.mode, self.supplement = mode, supplement
        self.ask, self.transport, self.publish_enabled = ask, transport, publish_enabled
        self.revision = code_revision() if publish_enabled else None

    def cursor(self):
        head = _fetch(self.repo)
        raw = _turn(self.repo, head)
        return {"id": json.loads(raw)["id"], "content_sha": overlay.blob_sha(raw)}

    def play(self, player, expected_sha, new_chat):
        _require(self.publish_enabled and self.ask and SHA.fullmatch(expected_sha)
                 and isinstance(player, str) and player.strip() and type(new_chat) is bool,
                 "Publication disabled or invalid input")
        _require(not re.fullmatch(r"(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9]+", player.strip()),
                 "Technical command")
        _require(not player_gate.META.match(player_gate._game_source(player).lstrip()),
                 "Out-of-game request")
        _require(self.revision == code_revision(), "Restart the host after a code change")
        head = _fetch(self.repo)
        if overlay.blob_sha(_turn(self.repo, head)) != expected_sha:
            raise Conflict("Stale action")
        with snapshot(self.repo, head) as root:
            ctx = Context(root, pins=self.pins, supplement=self.supplement,
                          receipts=lambda *args: _chain(root, head, *args))
            _require(expected_sha == ctx.nxt["turn_file"], "Unexpected TURN")
            turn = ctx.play(player, self.ask, new_chat=new_chat, mode=self.mode, transport=self.transport)
            _require(turn["player"] == player and turn["id"] == ctx.nxt["next_id"]
                     and self.revision == code_revision(), "Request changed")
            return publish(root, head, expected_sha, turn)


def _client(remote):
    endpoint = os.getenv("NPR_ENDPOINT", "https://api.openai.com/v1/chat/completions")
    writer = os.environ["NPR_WRITER_MODEL"]
    key = os.getenv("NPR_MODEL_API_KEY")
    _require("deepseek" not in writer.lower() and "deepseek" not in endpoint.lower(),
             "DeepSeek is the coauthor only")
    if remote:
        _require(key, "NPR_MODEL_API_KEY missing")
    return FreshChat(endpoint, writer, os.getenv("NPR_KEEPER_MODEL", writer),
                     arbiter_model=os.getenv("NPR_ARBITER_MODEL", writer),
                     allow_remote=remote, api_key=key)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", type=Path, required=True, help="Dedicated clone of game-state/shiki")
    cli.add_argument("--pins", type=Path, help="Local private clone or directory of pinned blobs")
    cli.add_argument("--literary-gm", type=Path, help="Local supplemental literary instructions")
    cli.add_argument("--coauthor", choices=("episode", "always", "off"), default="episode")
    cli.add_argument("--allow-remote", action="store_true", help="Trust configured HTTPS model for private arbitration")
    cli.add_argument("--publish", action="store_true", help="Enable paid calls and TURN publication")
    interface = cli.add_mutually_exclusive_group()
    interface.add_argument("--mcp", action="store_true", help="Serve loopback MCP for a private tunnel")
    interface.add_argument("--inbox", type=Path, help="Single-owner private file exchange directory")
    cli.add_argument("--port", type=int, default=8765)
    cli.add_argument("--expected", help="Expected predecessor TURN blob SHA for a single submission")
    cli.add_argument("--new-chat", action="store_true")
    cli.add_argument("--check", action="store_true", help="Inspect local snapshot without generation or writing")
    args = cli.parse_args(argv)
    try:
        _require(shutil.which("node"), "Node required")
        supplement = args.literary_gm.read_text(encoding="utf-8") if args.literary_gm else None
        _require(args.inbox is None or args.publish or args.check, "--inbox needs --publish")
        if args.check or not (args.publish or args.mcp):
            ctx = Context(args.state, pins=args.pins, supplement=supplement,
                          receipts=lambda *a: _chain(args.state, "HEAD", *a))
            print(json.dumps({"id": ctx.nxt["cursor"], "content_sha": ctx.nxt["turn_file"],
                              "episode": list(ctx.episode.recent), "chapter": bool(ctx.plan),
                              "word_index": (args.state / "archive/heuristic-recall/manifest.json").is_file(),
                              "semantic": bool(meaning.search(args.state, "Шики", limit=1)),
                              "dramaturgy": "dramaturgy" in ctx.story,
                              "supplement": bool(supplement), "publish": False}))
            return 0
        if args.publish:
            for identity in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
                git(args.state, "var", identity)
        if args.publish and args.coauthor != "off":
            _require(args.allow_remote and os.getenv("DEEPSEEK_API_KEY"),
                     "DeepSeek requires explicit remote access and a key")
        host = Host(args.state, pins=args.pins, supplement=supplement, mode=args.coauthor,
                    ask=_client(args.allow_remote) if args.publish else None, publish_enabled=args.publish)
        if args.mcp:
            from .scene_mcp import serve
            serve(host, args.port)
        elif args.inbox is not None:
            from .scene_inbox import serve
            serve(host, args.inbox)
        else:
            _require(args.expected, "--expected required")
            result = host.play(sys.stdin.buffer.read().decode("utf-8"), args.expected, args.new_chat)
            print(result["id"], result["content_sha"], file=sys.stderr)
            sys.stdout.write(result["gm"])
        return 0
    except Exception as exc:
        # Never echo stderr of git/Node, arguments, state, drafts or model responses.
        print("NPR:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

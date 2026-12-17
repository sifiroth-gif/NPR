"""Git snapshot and compare-and-swap primitives for the chat worker."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import hot, overlay
from .agent_api import require as _require

REF = "refs/heads/game-state/shiki"
TURN = hot.TURN_PATH
SHA = re.compile("[0-9a-f]{40}")


class Conflict(Exception):
    """The snapshot changed. Never rebase a decision onto a different turn."""


class FoldAdvanced(Conflict):
    """Remote head changed, but the exact predecessor TURN stayed intact."""

    def __init__(self, head):
        super().__init__("Derived fold advanced before publication")
        self.head = head


def git(repo, *args, data=None, timeout=120):
    return subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True,
                          timeout=timeout, check=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout


def _fetch(repo, ref=REF):
    git(repo, "fetch", "--no-tags", "origin", ref)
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
        git(repo, "worktree", "add", "--detach", "--no-checkout", "--quiet", str(root), head)
        try:
            if git(repo, "config", "--get", "--default", "false", "core.sparseCheckout").strip() == b"true":
                path = Path(git(repo, "rev-parse", "--path-format=absolute",
                                "--git-path", "info/sparse-checkout").decode().strip())
                if path.is_file():
                    git(root, "sparse-checkout", "set", "--no-cone", "--stdin", data=path.read_bytes())
            git(root, "reset", "--hard", head)
            if b"120000 " in git(root, "ls-files", "-s"):
                raise ValueError("Symlinks not supported in state")
            yield root
        finally:
            git(repo, "worktree", "remove", "--force", str(root))


def publish(root, head, expected, turn, *, ref=REF, allow_fold_advance=False):
    """Commit a single file, conditional on both the base tree and the TURN blob.

    A normal child of head is the only allowed update. The lease detects even
    a concurrent rewind. On uncertain transport read back once, never push twice.
    """
    from . import history_access
    versions = history_access.retracted_versions(root)
    raw = _turn(root, head)
    _require(not history_access.is_retracted(turn, versions)
             and not history_access.is_retracted(json.loads(raw), versions), "Retracted TURN")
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
        git(root, "push", "--force-with-lease=" + ref + ":" + head, "origin", commit + ":" + ref)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        remote = _fetch(root, ref)
        current = _turn(root, remote)
        decision = overlay.cas_decision(expected, current, turn)
        if decision["status"] != "already_written":
            if allow_fold_advance and remote != head and current == raw:
                raise FoldAdvanced(remote) from exc
            raise Conflict("Publication unconfirmed or concurrent edit") from exc
        oid = decision["sha"]
    return {"id": turn["id"], "content_sha": oid, "gm": turn["gm"]}

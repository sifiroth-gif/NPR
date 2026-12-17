"""Warm, single-consumer transport for the existing NPR bridge.

No gameplay logic lives here. Dedicated Git caches are refreshed only from
confirmed refs. The same bridge verifies every command and publishes via CAS.
The explicit repository switch prevents competition with the Actions executor.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import chat_bridge, meaning, scene_host as gitio

REPO = "sifiroth-gif/NPR"
ORIGIN = "https://github.com/" + REPO + ".git"
CHAT = "refs/heads/npr/chat"
STATE = "refs/heads/game-state/shiki"
MAIN = "refs/heads/main"
ROOT = Path(__file__).resolve().parents[1]
STOP = False


def emit(stage, **fields):
    print(json.dumps({"stage": stage, **fields}, ensure_ascii=False), flush=True)


def timed(stage, call, *args, **kwargs):
    started = time.monotonic()
    try:
        return call(*args, **kwargs)
    finally:
        emit(stage, seconds=round(time.monotonic() - started, 3))


def stop(*_):
    global STOP
    STOP = True


class GitHub:
    def __init__(self, token):
        if not token:
            raise ValueError("Missing GH_TOKEN")
        self.token = token
        self.etag = None
        self.head = None

    def get(self, route, etag=None):
        headers = {"Accept": "application/vnd.github+json",
                   "Authorization": "Bearer " + self.token,
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "NPR-resident-worker"}
        if etag:
            headers["If-None-Match"] = etag
        request = urllib.request.Request("https://api.github.com/repos/" + REPO + route,
                                         headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=15) as result:
                return json.load(result), result.headers.get("ETag")
        except urllib.error.HTTPError as error:
            if error.code == 304:
                return None, etag
            raise

    def chat_head(self):
        row, etag = self.get("/git/ref/heads/npr/chat", self.etag)
        if row is not None:
            self.head = row["object"]["sha"]
        self.etag = etag
        if not self.head or not chat_bridge.HEX.fullmatch(self.head):
            raise ValueError("Unexpected chat ref")
        return self.head

    def ref_head(self, ref):
        if ref not in (MAIN, STATE):
            raise ValueError("Invalid read-only ref")
        row, _ = self.get("/git/ref/" + ref.removeprefix("refs/"))
        head = row["object"]["sha"]
        if not chat_bridge.HEX.fullmatch(head):
            raise ValueError("Unexpected ref")
        return head

    def enabled(self):
        # Fail closed on missing permission, absent variable or a network error.
        try:
            row, _ = self.get("/actions/variables/NPR_EXECUTOR")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            raise
        return row.get("value") == "resident"


def git(repo, *args):
    return gitio.git(repo, *args).decode().strip()


def check_clone(path):
    if not (path / ".git").exists() or git(path, "remote", "get-url", "origin") != ORIGIN:
        raise ValueError("Not a dedicated NPR clone")


def sync(path, ref, observed=None):
    check_clone(path)
    current = git(path, "rev-parse", "HEAD")
    if observed == current:
        # Even with an unchanged ref, a failed CAS can leave staged changes.
        # Inspect tracked changes; do not reuse a dirty index.
        if git(path, "status", "--porcelain", "--untracked-files=no"):
            git(path, "reset", "--hard", current)
        return current
    git(path, "fetch", "--no-tags", "--no-recurse-submodules", "origin", ref)
    head = git(path, "rev-parse", "FETCH_HEAD")
    git(path, "reset", "--hard", head)
    return head


def pending(chat):
    request = chat / chat_bridge.REQUEST
    if not request.is_file():
        return False
    command = json.loads(request.read_text(encoding="utf-8"))
    result = chat / chat_bridge.RESULT
    previous = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else {}
    return command.get("nonce") != previous.get("nonce") or "status" not in previous and command.get("schema") == chat_bridge.PLAIN_SCHEMA


def verify_pins(chat, state):
    # The existing sealed cache must remain decryptable using the same secret
    # as Actions. Never generate a replacement or reveal its contents here.
    _, seal = chat_bridge._server_key()
    cache = chat / chat_bridge.PINS
    available = {}
    if cache.is_file():
        available = chat_bridge._decrypt(seal, chat_bridge._read(cache)["sealed"], "chapter cache")
    prepared = chat / chat_bridge.PREPARED
    if prepared.is_file():
        chat_bridge._decrypt(seal, chat_bridge._read(prepared)["sealed"], "prepared turn")
    with tempfile.TemporaryDirectory(prefix="npr-check-") as directory:
        ctx = chat_bridge._context(state, Path(directory), available, local_only=True)
        return ctx.nxt["cursor"]


def require_env():
    for key in ("GH_TOKEN", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY"):
        if not os.getenv(key):
            raise ValueError("Missing " + key)
    # No new bridge key: the old explicit key (or old DeepSeek fallback)
    # is necessary to read cached chapter and prepared capsules.
    chat_bridge._server_key()
    os.environ["NPR_CHAT_REF"] = CHAT
    os.environ["NPR_RESIDENT_FAST_SEND"] = "1"
    os.environ.pop("GITHUB_OUTPUT", None)
    if os.getenv("NPR_MEANING_MODEL") and meaning.encoder() is None:
        raise ValueError("E5 configured but unavailable")


def check(args, api):
    sync(args.chat, CHAT)
    sync(args.state, STATE)
    cursor = verify_pins(args.chat, args.state)
    emit("check", ok=True, cursor=cursor, pending=pending(args.chat),
         resident_enabled=api.enabled(), e5=meaning.encoder() is not None)


def update_engine(observed=None):
    check_clone(ROOT)
    current = git(ROOT, "rev-parse", "HEAD")
    if observed == current:
        return
    git(ROOT, "fetch", "--no-tags", "--no-recurse-submodules", "origin", MAIN)
    head = git(ROOT, "rev-parse", "FETCH_HEAD")
    if head == current:
        return
    # Only update the installed code at a command boundary. Restart Python
    # so imports never mix code from two versions. Dependencies are managed
    # by the installer, not silently installed by a running service.
    git(ROOT, "merge-base", "--is-ancestor", current, head)
    git(ROOT, "merge", "--ff-only", head)
    emit("engine_reload", revision=head)
    os.execv(sys.executable, [sys.executable, "-m", "rpg_engine.resident", *sys.argv[1:]])


def read_refs(api):
    """Independent authenticated GETs; no writes or speculative model calls."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        engine = pool.submit(api.ref_head, MAIN)
        state = pool.submit(api.ref_head, STATE)
        return engine.result(), state.result()


def recheck_request(chat, api, previous):
    observed = api.chat_head()
    return previous if observed == previous else sync(chat, CHAT, observed)


def serve(args, api):
    last_head = None
    backoff = args.interval
    while not STOP:
        try:
            remote = api.chat_head()
            if remote != last_head:
                start = time.monotonic()
                actual = timed("phone_sync_request", sync, args.chat, CHAT, remote)
                if not pending(args.chat):
                    last_head = actual
                elif timed("phone_executor_gate", api.enabled):
                    engine_head, state_head = timed("phone_refs", read_refs, api)
                    timed("phone_engine_check", update_engine, engine_head)
                    if STOP:
                        break
                    timed("phone_sync_state", sync, args.state, STATE, state_head)
                    # Re-read authenticated ref, only fetch if the request changed.
                    # The gate is still checked immediately before execution.
                    actual = timed("phone_recheck_request", recheck_request, args.chat, api, actual)
                    if pending(args.chat) and timed("phone_executor_recheck", api.enabled) and not STOP:
                        chat_bridge.worker(args.chat, args.state)
                        emit("resident_command", seconds=round(time.monotonic() - start, 3))
                    # The bridge's result commit may change the head. Observe
                    # the remote on the next poll; never assume success.
                    last_head = None
            backoff = args.interval
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError,
                gitio.Conflict) as error:
            # Do not expose paths, credentials, sealed material or model content.
            emit("resident_error", error=type(error).__name__)
            last_head = None
            backoff = min(60, max(10, backoff * 2))
        end = time.monotonic() + backoff
        while not STOP and time.monotonic() < end:
            time.sleep(min(0.5, max(0, end - time.monotonic())))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if not 3 <= args.interval <= 60:
        parser.error("interval must be 3–60 seconds")
    if len({ROOT.resolve(), args.chat.resolve(), args.state.resolve()}) != 3:
        parser.error("use three dedicated clones")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    args.lock.parent.mkdir(parents=True, exist_ok=True)
    with args.lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require_env()
        api = GitHub(os.getenv("GH_TOKEN"))
        check(args, api)
        if not args.check:
            serve(args, api)


if __name__ == "__main__":
    main()

"""Blocking NPR transport client for an authenticated host, CLI or MCP adapter.

No server is installed by this module. The GitHub Actions worker is unchanged
as execution authority. A timeout is not a failed turn or permission to replay.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .agent_api import dumps, object_response, require

REPO = "sifiroth-gif/NPR"
BRANCH = "npr/chat"
OPS = {"play", "prepare", "revise", "finish", "consult", "resume", "discard_draft"}


class Pending(RuntimeError):
    """The request may still be running; reconnect using its nonce."""


class TransportConflict(RuntimeError):
    pass


class Client:
    def __init__(self, token, *, opener=None, clock=time.monotonic, sleep=time.sleep):
        require(bool(token), "Set NPR_GITHUB_TOKEN (a token that can trigger Actions)")
        self.token = token
        self.opener = opener or urllib.request.build_opener()
        self.clock, self.sleep = clock, sleep

    def _api(self, path, *, body=None, etag=None, timeout=15):
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if etag:
            headers["If-None-Match"] = etag
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request("https://api.github.com/repos/" + REPO + "/" + path,
            data=dumps(body).encode("utf-8") if body is not None else None,
            headers=headers, method="PUT" if body is not None else "GET")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return object_response(response.read()), response.headers.get("ETag")
        except urllib.error.HTTPError as error:
            if error.code == 304:
                return None, etag
            raise

    def _head(self):
        item, _ = self._api("git/ref/heads/" + BRANCH)
        return item["object"]["sha"]

    def _file(self, name, ref, *, etag=None, timeout=15):
        entry, stamp = self._api("contents/" + name + "?ref=" + urllib.parse.quote(ref, safe=""),
                                 etag=etag, timeout=timeout)
        if entry is None:
            return None, stamp, None
        raw = base64.b64decode(entry["content"])
        return object_response(raw), stamp, entry["sha"]

    def submit(self, request):
        return self._submit(request)[0]

    def _submit(self, request):
        require(isinstance(request, dict) and set(request) == {"schema", "op", "nonce", "payload"}
                and request["schema"] == "npr-chat/2" and request["op"] in OPS
                and isinstance(request["nonce"], str) and re.fullmatch(r"[A-Za-z0-9._-]{8,100}", request["nonce"])
                and isinstance(request["payload"], dict), "Invalid NPR request")
        # Independent reads use one immutable tree, not two moving refs.
        head = self._head()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            request_read = pool.submit(self._file, "NPR_REQUEST.json", head)
            result_read = pool.submit(self._file, "NPR_RESULT.json", head)
            previous, _, sha = request_read.result()
            result, _, _ = result_read.result()
        nonce = request["nonce"]
        if previous.get("nonce") == nonce:
            if previous != request:
                raise TransportConflict("Nonce already belongs to different request")
            return nonce, self._terminal(result, nonce)
        if previous.get("nonce") != result.get("nonce"):
            raise TransportConflict("A different command is pending; reconnect to its nonce")
        if result.get("nonce") == nonce:
            raise TransportConflict("Nonce already completed")
        if result.get("status") == "draft" and result.get("recoverable"):
            if request["op"] not in ("resume", "discard_draft") or request["payload"] != {"reply_to": result["nonce"]}:
                raise TransportConflict("Resolve the recoverable draft first")
        body = {"branch": BRANCH, "sha": sha, "message": "NPR command " + nonce,
                "content": base64.b64encode((dumps(request) + "\n").encode()).decode()}
        try:
            self._api("contents/NPR_REQUEST.json", body=body)
        except (OSError, ValueError, KeyError):
            # A dropped PUT response is ambiguous: verify, do not submit twice.
            try:
                current, _, _ = self._file("NPR_REQUEST.json", BRANCH)
            except (OSError, ValueError, KeyError) as error:
                raise Pending("Submission unconfirmed: " + nonce) from error
            if current != request:
                raise TransportConflict("Submission not confirmed; inspect request before retry")
        return nonce, None

    @staticmethod
    def _terminal(result, nonce):
        if not result or result.get("nonce") != nonce or "status" not in result:
            return None
        if result["status"] == "draft":
            return {k: v for k, v in result.items() if k != "gm"}
        if result["status"] == "saved" and not all(
                isinstance(result.get(k), str) and result[k].strip() for k in ("gm", "id", "content_sha")):
            raise TransportConflict("Missing saved scene or CAS receipt")
        return result

    def wait(self, nonce, *, timeout=180, interval=3):
        require(isinstance(nonce, str) and re.fullmatch(r"[A-Za-z0-9._-]{8,100}", nonce)
                and 0 < timeout <= 600 and 0 < interval <= 30, "Invalid wait parameters")
        until = self.clock() + timeout
        etag = None
        while self.clock() < until:
            try:
                result, etag, _ = self._file("NPR_RESULT.json", BRANCH, etag=etag,
                    timeout=min(15, max(.1, until - self.clock())))
                if confirmed := self._terminal(result, nonce):
                    return confirmed
            except urllib.error.HTTPError as error:
                if error.code not in (408, 429, 500, 502, 503, 504):
                    raise
            except (OSError, ValueError, KeyError):
                pass
            remaining = until - self.clock()
            if remaining > 0:
                self.sleep(min(interval, remaining))
        raise Pending("No confirmed result yet; reconnect to nonce " + nonce)

    def execute(self, request, *, timeout=180):
        nonce, confirmed = self._submit(request)
        return confirmed or self.wait(nonce, timeout=timeout)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--timeout", type=float, default=180)
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("execute", help="read one npr-chat/2 request from stdin and return result")
    wait = sub.add_parser("wait", help="reconnect without submitting again")
    wait.add_argument("nonce")
    args = cli.parse_args(argv)
    client = Client(os.getenv("NPR_GITHUB_TOKEN"))
    try:
        if args.command == "execute":
            result = client.execute(object_response(sys.stdin.buffer.read()), timeout=args.timeout)
        else:
            result = client.wait(args.nonce, timeout=args.timeout)
    except (Pending, TransportConflict) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())

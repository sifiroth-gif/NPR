"""Single-owner transport for chat clients with file access but no custom MCP.

Only two regular files in an explicitly selected private directory. The caller
cannot choose filesystem paths, remote addresses, the model or the target ref.
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from .scene_host import Conflict, SHA
from .scene_pipeline import ROOT, _require

REQUEST = "NPR_REQUEST.json"
RESULT = "NPR_RESULT.json"
SCHEMA = "npr-inbox/1"


class Inbox:
    """One outstanding ticket. Restart always invalidates previous requests."""

    def __init__(self, host, folder):
        self.host = host
        self.folder = Path(folder).resolve(strict=True)
        _require(host.publish_enabled and self.folder.is_dir()
                 and not any(self.folder.is_relative_to(p) for p in (ROOT, host.repo)),
                 "Select a dedicated directory outside the repositories")
        self.request, self.result = self.folder / REQUEST, self.folder / RESULT
        _require(not (self.request.is_symlink() or self.result.is_symlink()), "No symlinks")
        if self.result.exists():
            previous = json.loads(self.result.read_text(encoding="utf-8"))
            _require(previous.get("schema") == SCHEMA, "Existing unrelated file")
        self._ready("ready", host.cursor())

    def _write(self, record):
        payload = {"schema": SCHEMA, **record}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.folder,
                                         delete=False, prefix=".npr-") as stream:
            tmp = Path(stream.name)
            try:
                json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, self.result)
        finally:
            tmp.unlink(missing_ok=True)

    def _ready(self, status, data, reply_to=None):
        self.ticket = secrets.token_hex(16)
        self._write({"status": status, "ticket": self.ticket, "reply_to": reply_to, **data})

    def poll(self):
        try:
            if self.request.is_symlink() or not self.request.is_file():
                return False
            with self.request.open("rb") as stream:
                raw = stream.read(256 * 1024 + 1)
            if len(raw) > 256 * 1024:
                return False
            request = json.loads(raw.decode("utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return False  # File may still be syncing. Never execute a partial document.
        if (not isinstance(request, dict) or request.get("ticket") != self.ticket
                or set(request) != {"ticket", "player", "expected_sha", "new_chat"}
                or not isinstance(request["player"], str) or not request["player"].strip()
                or not isinstance(request["expected_sha"], str)
                or not SHA.fullmatch(request["expected_sha"]) or type(request["new_chat"]) is not bool):
            return False
        ticket = request.pop("ticket")
        self.ticket = None
        self._write({"status": "pending", "reply_to": ticket})
        try:
            saved = self.host.play(**request)
        except Exception as exc:
            self._ready("conflict" if isinstance(exc, Conflict) else "failed",
                        {**self.host.cursor(), "error": type(exc).__name__}, ticket)
        else:
            self._ready("saved", saved, ticket)
        return True


def serve(host, folder):
    inbox = Inbox(host, folder)
    while True:
        inbox.poll()
        time.sleep(2)

"""Single-owner, loopback-only MCP endpoint for a private Secure MCP Tunnel.

Streamable HTTP, JSON responses (2025-11-25). Jobs are local to this process.
No remote caller can supply a path, API endpoint, token, prompt or custom tool.
"""
from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .scene_host import Conflict, SHA

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def _tool(name, description, fields, *, write=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields,
                            "required": list(fields), "additionalProperties": False},
            "annotations": {"readOnlyHint": not write, "destructiveHint": write,
                            "idempotentHint": True, "openWorldHint": name != "npr_result"}}


CURSOR = _tool("npr_cursor", "Текущий ID и SHA принятого хода. Ничего не меняет.", {})
TURN = _tool("npr_turn", "Только по явной игровой заявке пользователя. Платная генерация и запись "
             "одного хода Шики в GitHub. Передай текст дословно. Технические вопросы исключены. "
             "После запуска вызывай npr_result с полученным job.", {
                 "player": {"type": "string", "minLength": 1},
                 "expected_sha": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
                 "new_chat": {"type": "boolean"}}, write=True)
RESULT = _tool("npr_result", "Проверка запущенного хода. При pending запроси снова. "
               "После saved верни только gm дословно. При ошибке не придумывай эпизод.",
               {"job": {"type": "string", "pattern": "^[0-9a-f]{64}$"}})


class Jobs:
    """One outstanding turn. Repeated submissions never start a second paid job."""
    def __init__(self, host):
        self.host = host
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.job = self.future = None

    def close(self):
        self.pool.shutdown(wait=True)

    def call(self, name, args):
        if name == "npr_cursor" and not args:
            with self.lock:
                if self.future and not self.future.done():
                    return {"status": "pending", "job": self.job}
                return self.host.cursor()
        if not self.host.publish_enabled:
            raise ValueError("Read only")
        if name == "npr_turn":
            if (set(args) != set(TURN["inputSchema"]["properties"])
                    or not isinstance(args["player"], str) or not args["player"].strip()
                    or not SHA.fullmatch(args["expected_sha"]) or type(args["new_chat"]) is not bool):
                raise ValueError("Invalid request")
            key = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()
            with self.lock:
                if key != self.job:
                    if self.future and not self.future.done():
                        return {"status": "busy"}
                    self.job = key
                    self.future = self.pool.submit(self.host.play, **args)
                return {"status": "submitted", "job": key}
        if name != "npr_result" or set(args) != {"job"}:
            raise ValueError("Unknown request")
        with self.lock:
            if not self.future or args["job"] != self.job:
                return {"status": "unknown", "action": "check_cursor"}
            future = self.future
        try:
            return {"status": "saved", **future.result(timeout=8)}
        except TimeoutError:
            if not future.done():
                return {"status": "pending", "job": args["job"]}
            return {"status": "failed", "action": "check_cursor"}
        except Conflict:
            return {"status": "conflict", "action": "check_cursor"}
        except Exception as exc:
            return {"status": "failed", "error": type(exc).__name__, "action": "check_cursor"}

    def rpc(self, msg):
        response = {"jsonrpc": "2.0", "id": msg.get("id")}
        method, params = msg.get("method"), msg.get("params", {})
        if method == "initialize":
            version = params.get("protocolVersion")
            result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "npr-shiki", "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [CURSOR, TURN, RESULT] if self.host.publish_enabled else [CURSOR]}
        elif method == "tools/call":
            try:
                value = self.call(params["name"], params.get("arguments", {}))
                failed = value.get("status") in ("failed", "conflict", "unknown", "busy")
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                          "isError": failed}
            except Exception:
                result = {"isError": True, "content": [{"type": "text", "text": "Request rejected"}]}
        else:
            return {**response, "error": {"code": -32601, "message": "Method not found"}}
        return {**response, "result": result}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_error(405)

    def do_POST(self):
        port = self.server.server_port
        if self.path != "/mcp":
            return self.send_error(404)
        if self.headers.get("Origin") or self.headers.get("Host") not in (
                f"127.0.0.1:{port}", f"localhost:{port}"):
            return self.send_error(403)
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        if self.headers.get("MCP-Protocol-Version", VERSIONS[0]) not in VERSIONS:
            return self.send_error(400)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 256 * 1024:
                return self.send_error(413)
            msg = json.loads(self.rfile.read(length))
            if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0"
                    or not isinstance(msg.get("params", {}), dict)):
                return self.send_error(400)
        except (ValueError, RecursionError):
            return self.send_error(400)
        if "id" not in msg:
            self.send_response(202)
            self.end_headers()
            return
        body = json.dumps(self.server.jobs.rpc(msg), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def serve(host, port):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.jobs = Jobs(host)
        try:
            server.serve_forever()
        finally:
            server.jobs.close()

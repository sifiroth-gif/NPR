"""Fixed model roles and bounded JSON calls. Provider data never enters the game log."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal

DEEPSEEK = "deepseek-flash"
KEEPER = "nvidia/nemotron-3.5-super-vl:free"
ROUTES = {
    "arbiter": ("https://api.deepseek.com/chat/completions", "DEEPSEEK_API_KEY", DEEPSEEK),
    "keeper": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY", KEEPER),
}
ZERO_PRICE = {key: 0 for key in ("prompt", "completion", "request", "image", "audio")}
MAX_REPLY = 1024 * 1024


def _object(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_STRING = {"type": "string"}
_STRINGS = {"type": "array", "items": _STRING}
_FACT = _object({
    "kind": {"type": "string", "enum": ["action", "intent", "proposal", "agreement", "obligation",
        "relationship", "trait", "condition", "belief", "fact", "world_line", "contradiction"]},
    "status": {"type": "string", "enum": ["current", "historical", "open", "closed", "uncertain"]},
    "text": _STRING, "actors": _STRINGS, "holder": {"type": ["string", "null"]}, "sources": _STRINGS,
})
_FACTS = {"type": "array", "items": _FACT}


def _keeper_format(stage, data):
    allowed = list(data.get("sources") or {})
    if data.get("turn_id"):
        allowed.append(data["turn_id"])
    fact = _object({**_FACT["properties"], "sources": {"type": "array", "minItems": 1,
                                                       "items": {"type": "string", "enum": allowed}}})
    facts = {**_FACTS, "items": fact, "maxItems": 9 if stage == "recall" else 16}
    properties = {"facts": facts}
    if stage != "recall":
        # Explicit keys keep the grammar closed, with null meaning no new state.
        states = {actor: {"type": ["string", "null"]} for actor in data.get("actors") or []}
        properties.update({"line": _STRING, "situation": _STRING, "states": _object(states)})
    return {"type": "json_schema", "json_schema": {"name": "npr_memory", "strict": True,
                                                     "schema": _object(properties)}}


REVIEW_TOOL = "record_review"
REVIEW_SCHEMA = _object({
    "status": {"type": "string", "enum": ["accept", "author"]},
    "units": {"type": "array", "items": {"type": "string", "enum": [
        "spoken", "done", "attempt", "interrupted", "deferred", "delegated", "context"]}},
    "evidence": {"type": "array", "items": _object({"id": _STRING, "quote": _STRING})},
    "patch": {"type": "array", "items": _object({"field": _STRING, "value_json": _STRING})},
    "scope": {"type": "string", "enum": ["none", "player_will", "mechanics", "canon", "knowledge", "reaction"]},
    "actor": _STRING,
    "quote": _STRING,
    "issue": _STRING,
})


def _review_data(arguments):
    row = object_response(arguments)
    require(set(row) == set(REVIEW_SCHEMA["properties"]), "Unexpected review arguments")
    if row["status"] == "author":
        return {key: row[key] for key in ("status", "scope", "actor", "quote", "issue")}
    require(row["status"] == "accept", "Unknown review status")
    evidence = {entry["id"]: entry["quote"] for entry in row["evidence"]}
    require(len(evidence) == len(row["evidence"]), "Duplicate evidence slot")
    patch = {}
    for entry in row["patch"]:
        key = entry["field"]
        require(key not in patch, "Duplicate delta field")
        patch[key] = object_response('{"value":' + entry["value_json"] + "}")["value"]
    return {"status": "accept", "units": row["units"], "evidence": evidence, "delta": patch}


class ProviderUnavailable(RuntimeError):
    def __init__(self, role, reason):
        self.role, self.reason = role, reason
        super().__init__(f"{role}: {reason}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha_text(text):
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def object_response(raw):
    def pairs(items):
        result = {}
        for k, v in items:
            require(k not in result, "duplicate JSON key")
            result[k] = v
        return result

    def reject_constant(value):
        raise ValueError("nonfinite JSON value")

    result = json.loads(raw, object_pairs_hook=pairs, parse_constant=reject_constant)
    require(isinstance(result, dict), "expected JSON object")
    return result


class Models:
    def __init__(self, emit=None, *, opener=None, timeout=40):
        self.emit = emit
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.timeout = timeout

    def call(self, role, stage, prompt, data, *, deliberate=False):
        url, env, model = ROUTES[role]
        key = os.environ.get(env)
        review = role == "arbiter" and stage in ("submit_review", "repair_review")
        if not key:
            raise ProviderUnavailable(role, "missing " + env)
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": dumps(data)},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 9500 if deliberate else 3200,
            "stream": False,
        }
        if role == "keeper":
            body["provider"] = {"allow_fallbacks": False, "only": ["nvidia"],
                                "max_price": ZERO_PRICE, "require_parameters": True}
            body["response_format"] = _keeper_format(stage, data)
            body["reasoning"] = {"exclude": True, **({"max_tokens": 1024} if deliberate else {"enabled": False})}
        else:
            body["thinking"] = {"type": "enabled" if deliberate else "disabled"}
            if deliberate:
                body["reasoning_effort"] = "high"
        if review:
            # The function is an output envelope; it cannot execute code or change state.
            url = "https://api.deepseek.com/beta/chat/completions"
            body.pop("response_format")
            body["tools"] = [{"type": "function", "function": {
                "name": REVIEW_TOOL, "description": "Return a semantic, source-bound technical review.",
                "strict": True, "parameters": REVIEW_SCHEMA}}]
            body["tool_choice"] = {"type": "function", "function": {"name": REVIEW_TOOL}}
        request = urllib.request.Request(
            url, dumps(body).encode("utf-8"),
            {"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        start = time.monotonic()
        usage = {}
        status = "ok"
        try:
            response = self._send(request, role)
            usage = response.get("usage") or {}
            require(isinstance(usage, dict), "invalid usage")
            if role == "keeper" and usage.get("cost") is not None and Decimal(str(usage["cost"])) != 0:
                raise ProviderUnavailable(role, "nonzero usage on the free route")
            if review:
                return self._review_content(response, role)
            try:
                return self._content(response, role)
            except ProviderUnavailable as malformed:
                if role != "arbiter" or malformed.reason not in ("empty JSON", "malformed JSON"):
                    raise
                # DeepSeek's JSON mode can return blank content on invalid JSON.
                # A single format recovery can reuse the same mechanical input.
                self._emit(stage + "_json_failure", role, model, deliberate, start, usage, malformed.reason)
                body.pop("response_format")
                body["messages"][0]["content"] = (
                    "Respond with one syntactically valid JSON object, without Markdown.\n"
                    + body["messages"][0]["content"])
                retry = urllib.request.Request(url, dumps(body).encode("utf-8"), request.headers)
                start = time.monotonic()
                response = self._send(retry, role)
                usage = response.get("usage") or {}
                return self._content(response, role)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            status = "invalid provider envelope"
            raise ProviderUnavailable(role, status) from None
        except ProviderUnavailable as error:
            status = error.reason
            raise
        finally:
            self._emit(stage, role, model, deliberate, start, usage, status)

    def _send(self, request, role):
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_REPLY + 1)
            require(len(raw) <= MAX_REPLY, "oversize reply")
            return object_response(raw)
        except urllib.error.HTTPError as error:
            raise ProviderUnavailable(role, f"http {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProviderUnavailable(role, "transport timeout or failure") from None

    @staticmethod
    def _review_content(response, role):
        choice = response["choices"][0]
        calls = choice["message"].get("tool_calls") or []
        if choice.get("finish_reason") not in ("tool_calls", "stop") or len(calls) != 1:
            raise ProviderUnavailable(role, "incomplete structured review")
        function = calls[0]["function"]
        if function.get("name") != REVIEW_TOOL:
            raise ProviderUnavailable(role, "unexpected structured review envelope")
        try:
            return _review_data(function["arguments"])
        except ValueError:
            raise ProviderUnavailable(role, "malformed structured review arguments") from None


    @staticmethod
    def _content(response, role):
        import re
        choice = response["choices"][0]
        if choice.get("finish_reason") != "stop":
            reason = choice.get("finish_reason")
            label = reason if reason in {"length", "content_filter", "tool_calls"} else "unknown"
            raise ProviderUnavailable(role, "finish " + label)
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ProviderUnavailable(role, "empty JSON")
        content = content.strip()
        fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", content, re.S | re.I)
        try:
            return object_response(fenced[1] if fenced else content)
        except ValueError:
            raise ProviderUnavailable(role, "malformed JSON") from None

    def _emit(self, stage, role, model, deliberate, start, usage, status):
        if not self.emit:
            return
        usage = usage if isinstance(usage, dict) else {}
        counts = {k: v for k, v in usage.items() if k in {
            "prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
        } and type(v) is int and v >= 0}
        if role == "keeper" and status == "ok" and usage.get("cost") == 0:
            counts["cost_usd_reported"] = 0
        self.emit({"stage": stage, "model": model, "deliberate": deliberate,
                   "seconds": round(time.monotonic() - start, 3), "status": status, **counts})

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
def _array(items):
    return {"type": "array", "items": items}


_STRINGS = _array(_STRING)
MEMORY_KINDS = ("action", "intent", "proposal", "agreement", "obligation", "relationship",
                "trait", "condition", "belief", "fact", "world_line", "contradiction")
MEMORY_STATES = ("current", "historical", "open", "closed", "uncertain")
_FACT = _object({
    "kind": {"type": "string", "enum": list(MEMORY_KINDS)},
    "status": {"type": "string", "enum": list(MEMORY_STATES)},
    "text": _STRING, "actors": _STRINGS, "holder": {"type": ["string", "null"]}, "sources": _STRINGS,
})
_FACTS = _array(_FACT)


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
_DELTA = _array(_object({"field": _STRING, "value_json": _STRING}))
REVIEW_FIELDS = ("scene", "cast", "shiki", "knowledge_events", "entity_facts", "things", "plot",
                 "threads", "obligations", "canon+", "cognition")
REVIEW_SCHEMA = _object({
    "status": {"type": "string", "enum": ["accept", "author"]},
    "units": {"type": "array", "items": {"type": "string", "enum": [
        "spoken", "done", "attempt", "interrupted", "deferred", "delegated", "context"]}},
    "evidence": {"type": "array", "items": _object({"id": _STRING, "quote": _STRING})},
    "patch": _array(_object({"field": {"type": "string", "enum": list(REVIEW_FIELDS)},
                             "value_json": _STRING})),
    "memory": _array(_object({
        "index": {"type": "integer"}, "decision": {"type": "string", "enum": ["omit", "clarify"]},
        "kind": {"type": "string", "enum": ["", *MEMORY_KINDS]},
        "status": {"type": "string", "enum": ["", *MEMORY_STATES]},
        "text": _STRING,
    })),
    "scope": {"type": "string", "enum": ["none", "player_will", "mechanics", "canon", "knowledge", "reaction"]},
    "actor": _STRING,
    "quote": _STRING,
    "issue": _STRING,
})

ARBITRATION_TOOL = "record_arbitration"
ARBITRATION_SCHEMA = _object({
    "status": {"type": "string", "enum": ["resolved", "lookup", "blocked"]},
    "reason": _STRING,
    "lookup": _object({"turns": _STRINGS, "cards": _STRINGS, "truth": _STRINGS,
                       "state": _STRINGS, "query": _STRING}),
    "at": _STRING,
    "place": _STRING,
    "scene": _object({"present": _STRINGS, "positions": _STRING}),
    "patch": _DELTA,
    "decision": _object({
        "result": _STRING, "change": _STRING, "acts": _STRINGS, "cause": _STRING,
        "interventions": _array(_object({"id": _STRING, "at": _STRING, "mode": _STRING,
                                         "basis": _STRING, "roll_json": _STRING})),
        "disclosures": _array(_object({"id": _STRING, "channel": _STRING, "access": _STRING})),
    }),
    "visible": _object({
        "setting": _STRING, "shiki": _STRING, "senses": _STRING, "boundary": _STRING,
        "history": _STRINGS,
        "people": _array(_object({"name": _STRING, "portrayal": _STRING, "relationship": _STRING,
                                   "knowledge_limit": _STRING, "sources": _STRINGS})),
    }),
    "suggestion": _object({"actor": _STRING, "initiative": _STRING}),
})


def _value(text):
    try:
        return object_response('{"value":' + text + "}")["value"]
    except json.JSONDecodeError as error:
        raise ValueError("invalid delta JSON at " + str(error.pos)) from None


def _delta(rows):
    result = {}
    for entry in rows:
        key = entry["field"]
        require(key not in result, "Duplicate delta field")
        result[key] = _value(entry["value_json"])
    return result


def _arbitration_data(row):
    if row["status"] == "lookup":
        return {"lookup": row["lookup"]}
    if row["status"] == "blocked":
        return {"blocked": True, "reason": row["reason"]}
    require(row["status"] == "resolved", "Unknown arbitration status")
    decision = row["decision"]
    for item in decision.get("interventions", []):
        roll = item.pop("roll_json")
        if roll:
            item["roll"] = _value(roll)
    delta = _delta(row.get("patch", []))
    delta["scene"] = row["scene"]
    return {"at": row["at"], "place": row["place"], "d": delta,
            "decision": decision, "visible": row["visible"], "suggestion": row["suggestion"]}


def _review_data(row):
    if row["status"] == "author":
        return {key: row[key] for key in ("status", "scope", "actor", "quote", "issue")}
    require(row["status"] == "accept", "Unknown review status")
    evidence = {entry["id"]: entry["quote"] for entry in row["evidence"]}
    require(len(evidence) == len(row["evidence"]), "Duplicate evidence slot")
    return {"status": "accept", "units": row["units"], "evidence": evidence,
            "delta": _delta(row["patch"]), "memory": row["memory"]}


ARBITRATION = (ARBITRATION_TOOL, "Return grounded possibilities, mechanics, or a source lookup.",
               ARBITRATION_SCHEMA, _arbitration_data)
REVIEW = (REVIEW_TOOL, "Return a semantic, source-bound technical review.", REVIEW_SCHEMA, _review_data)
REQUIRED_ARGUMENTS = {
    "resolved": {"status", "at", "place", "scene", "decision", "visible"},
    "lookup": {"status", "lookup"},
    "blocked": {"status", "reason"},
}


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
        tool = None
        if not key:
            raise ProviderUnavailable(role, "missing " + env)
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": dumps(data)},
            ],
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
            tool = REVIEW if stage in ("submit_review", "repair_review") else ARBITRATION
        if tool:
            # The function is an output envelope; it cannot execute code or change state.
            url = "https://api.deepseek.com/beta/chat/completions"
            name, description, schema, _ = tool
            body["tools"] = [{"type": "function", "function": {
                "name": name, "description": description, "strict": True, "parameters": schema}}]
            body["tool_choice"] = {"type": "function", "function": {"name": name}}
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
            if not tool:
                return self._content(response, role)
            try:
                return self._tool_content(response, role, tool)
            except ProviderUnavailable as error:
                if not error.reason.startswith("malformed structured arguments"):
                    raise
                # One format repair. Feed the previous structured answer, when readable, as data.
                self._emit(stage + "_format_failure", role, model, deliberate, start, usage, error.reason)
                call = response["choices"][0]["message"]["tool_calls"][0]["function"]
                repair = {**data, "format_repair": error.reason}
                try:
                    repair["prior_arguments"] = object_response(call["arguments"])
                except (ValueError, TypeError, KeyError):
                    pass
                body["messages"][1]["content"] = dumps(repair)
                body["messages"][0]["content"] = (prompt + "\nИсправь только структуру вызова. "
                    "Сохрани исход, данные, кости и причинные основания. "
                    "Верни только обоснованные исправления, соблюдай JSON-экранирование строковых значений.")
                retry = urllib.request.Request(url, dumps(body).encode("utf-8"), request.headers)
                start = time.monotonic()
                response = self._send(retry, role)
                usage = response.get("usage") or {}
                return self._tool_content(response, role, tool)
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
    def _tool_content(response, role, tool):
        name, _, schema, decode = tool
        choice = response["choices"][0]
        calls = choice["message"].get("tool_calls") or []
        if choice.get("finish_reason") not in ("tool_calls", "stop") or len(calls) != 1:
            raise ProviderUnavailable(role, "incomplete structured " + name)
        function = calls[0]["function"]
        if function.get("name") != name:
            raise ProviderUnavailable(role, "unexpected structured response envelope")
        try:
            arguments = object_response(function["arguments"])
            required = REQUIRED_ARGUMENTS.get(arguments.get("status"), set(schema["properties"])) \
                if tool is ARBITRATION else set(schema["properties"])
            missing = required - arguments.keys()
            require(not missing, "missing " + ", ".join(sorted(missing)))
            if tool is ARBITRATION:
                arguments.setdefault("suggestion", {})
            return decode(arguments)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            if isinstance(error, json.JSONDecodeError):
                issue = "invalid JSON at " + str(error.pos)
            elif isinstance(error, KeyError) and error.args[0] in {
                    "field", "value_json", "roll_json", "status", "patch", "scene", "suggestion"}:
                issue = "missing " + error.args[0]
            elif isinstance(error, ValueError) and str(error).startswith(
                    ("missing ", "Duplicate delta field", "invalid delta JSON at ")):
                issue = str(error)
            else:
                issue = "invalid value"
            raise ProviderUnavailable(role, "malformed structured arguments for " + name + " (" + issue + ")") from None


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

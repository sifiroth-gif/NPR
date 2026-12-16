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
        if not key:
            raise ProviderUnavailable(role, "missing " + env)
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": dumps(data)},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 5500 if deliberate else 3200,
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
        request = urllib.request.Request(
            url, dumps(body).encode("utf-8"),
            {"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        start = time.monotonic()
        usage = {}
        status = "ok"
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_REPLY + 1)
            require(len(raw) <= MAX_REPLY, "oversize reply")
            result = object_response(raw)
            choice = result["choices"][0]
            usage = result.get("usage") or {}
            require(isinstance(usage, dict), "invalid usage")
            if role == "keeper":
                # Some endpoints report an internal snapshot identifier. The free route
                # is pinned on request; when billed usage is returned it must equal zero.
                if usage.get("cost") is not None and Decimal(str(usage["cost"])) != 0:
                    raise ProviderUnavailable(role, "nonzero usage on the free route")
            require(choice.get("finish_reason") == "stop", "incomplete reply")
            content = choice["message"]["content"].strip()
            # Some OpenRouter providers accept json_object but still wrap one object.
            if content.startswith("\x60\x60\x60json\n") and content.endswith("\n\x60\x60\x60"):
                content = content[8:-4]
            return object_response(content)
        except urllib.error.HTTPError as exc:
            status = f"http {exc.code}"
            raise ProviderUnavailable(role, status) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            status = "transport timeout or failure"
            raise ProviderUnavailable(role, status) from None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            status = "invalid or incomplete response"
            raise ProviderUnavailable(role, status) from None
        except ProviderUnavailable:
            status = "provider rejected"
            raise
        finally:
            if self.emit:
                counts = {k: v for k, v in usage.items() if k in {
                    "prompt_tokens", "completion_tokens", "total_tokens",
                    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
                } and type(v) is int and v >= 0}
                if role == "keeper" and status == "ok" and usage.get("cost") == 0:
                    counts["cost_usd_reported"] = 0
                self.emit({"stage": stage, "model": model, "deliberate": deliberate,
                           "seconds": round(time.monotonic() - start, 3), "status": status, **counts})

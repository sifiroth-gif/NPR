"""Fixed model roles and bounded JSON calls. Provider data never enters the game log."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal

DEEPSEEK = "deepseek-flash"
KEEPER = "nvidia/nemotron-3-ultra-550b-a55b:free"
ROUTES = {
    "writer": ("https://api.deepseek.com/beta/chat/completions", "DEEPSEEK_API_KEY", DEEPSEEK),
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


ARCHIVE_RECEIPT = _object({"turn": _STRING, "field": _STRING, "quote": _STRING})
ARCHIVE_CLAIM = _object({
    "turn": _STRING, "field": _STRING, "quote": _STRING,
    "subject": _STRING, "predicate": _STRING, "object": _STRING,
    "related": _STRINGS, "holder": _STRING, "event_at": _STRING,
    "modality": {"type": "string", "enum": ["event", "condition", "relationship",
        "knowledge", "reported", "intent", "belief", "speech", "correction", "uncertain"]},
})
ARCHIVE_STUDY = ("record_archive_study", "Source-bound reading of an archive batch.",
    _object({"receipts": _array(ARCHIVE_RECEIPT), "claims": _array(ARCHIVE_CLAIM)}), lambda row: row)


def _keeper_format(stage, data, *, consult=False):
    if stage == "archive_study":
        return {"type": "json_schema", "json_schema": {"name": "npr_archive_study",
                    "strict": True, "schema": ARCHIVE_STUDY[2]}}
    if stage == "archive_audit":
        properties = {"decisions": _array(_object({"index": {"type": "integer"},
                        "keep": {"type": "boolean"}, "reason": _STRING}))}
        return {"type": "json_schema", "json_schema": {"name": "npr_archive_audit",
                    "strict": True, "schema": _object(properties)}}
    if stage == "scene_review":
        finding = {"old": _STRING, "source": _STRING, "evidence": _STRING, "reason": _STRING}
        properties = {"edits": _array(_object({**finding, "new": _STRING})),
                      "refresh_projection": {"type": "boolean"},
                      "unresolved": _array(_object(finding))}
        if "historical_spans" in data:
            properties["history_checks"] = _array(_object({"index": {"type": "integer"},
                "status": {"type": "string", "enum": ["grounded", "not_historical", "needs_edit"]},
                "source": _STRING, "evidence": _STRING, "reason": _STRING}))
        return {"type": "json_schema", "json_schema": {"name": "npr_scene_review",
                    "strict": True, "schema": _object(properties)}}
    allowed = list(data.get("sources") or {})
    if data.get("turn_id"):
        allowed.append(data["turn_id"])
    fact = _object({**_FACT["properties"], "sources": {"type": "array", "minItems": 1,
                                                       "items": {"type": "string", "enum": allowed}}})
    if stage == "recall":
        fact = _object({**fact["properties"], "evidence": _object({
            "source": {"type": "string", "enum": allowed}, "quote": _STRING,
            "subject": _STRING, "recipient": _STRING})})
    facts = {**_FACTS, "items": fact, "maxItems": 9 if stage == "recall" else 16}
    if stage == "advise":
        properties = {"answer": _STRING, "uncertainty": _STRING, "sources": _STRINGS}
        return {"type": "json_schema", "json_schema": {"name": "npr_advice", "strict": True,
                                                         "schema": _object(properties)}}
    properties = {"facts": facts}
    if consult and stage == "recall":
        properties["peer_question"] = _STRING
        properties["peer_target"] = {"type": "string", "enum": ["writer", "gpt", "none"]}
    if stage != "recall":
        # Explicit keys keep the grammar closed, with null meaning no new state.
        states = {actor: {"type": ["string", "null"]} for actor in data.get("actors") or []}
        properties.update({"line": _STRING, "situation": _STRING, "states": _object(states),
                           "units": _array({"type": "string", "enum": [
                               "spoken", "done", "attempt", "interrupted", "deferred", "delegated", "context"]}),
                           "evidence": _array(_object({"id": _STRING, "quote": _STRING})),
                           "patch": _array(_object({"field": {"type": "string", "enum": list(PROJECTION_FIELDS)},
                                                    "value_json": _STRING}))})
    return {"type": "json_schema", "json_schema": {"name": "npr_memory", "strict": True,
                                                     "schema": _object(properties)}}


PROJECTION_FIELDS = ("scene", "cast", "shiki", "knowledge_events", "entity_facts", "things", "plot",
                     "threads", "obligations", "canon+", "cognition")

# Keep wire types at the tool boundary. The author should not have to infer
# a JSON patch shape from the prose, or restate facts as ledger mutations.
_DELTA = {
    **_array(_object({"field": {"type": "string", "enum": list(PROJECTION_FIELDS)},
                      "value_json": _STRING})),
    "description": (
        "По умолчанию []. Пиши только дополнительные изменения учёта из editable_fields. "
        "positions, states, situation и facts уже сохранены отдельно. Договорённости относятся к facts. "
        "value_json кодирует объект. Для cast это {id:{state:текст}}, shiki — {body:текст}, "
        "threads — {id:{state:текст}}, plot — {id:{touch:true}} для существующей линии. "
        "things — {id:{was:{holder:id},now:{holder:id}}} для смены владельца учтённой вещи. "
        "Исключение knowledge_events — список [{actor:id,claim:текст,source:ID хода,channel:witness или told_in_scene}] "
        "для очевидца или слушателя в этой сцене."
    ),
}

# Decode earlier tool-shaped arbitration as well as native GPT decisions.
# The current wire contract is in Turn.prepare and docs/SCENE_PIPELINE.md.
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
            **{k: row[k] for k in ("interruption", "event_background") if k in row},
            "decision": decision, "visible": row["visible"], "suggestion": row.get("suggestion", {})}


WRITER_SCHEMA = _object({
    "scene": _STRING, "line": _STRING, "situation": _STRING, "positions": _STRING,
    "states": _array(_object({"actor": _STRING, "state": _STRING})),
    "facts": _array(_object({**_FACT["properties"], "holder": _STRING})), "units": _STRINGS,
    "evidence": _array(_object({"id": _STRING, "quote": _STRING})),
    "patch": _DELTA,
})


def _writer_data(row):
    # A complete scene is the primary response. Auxiliary fields are optional
    # at decoding time even when the provider was asked for them.
    scene = row.get("scene")
    require(isinstance(scene, str) and bool(scene.strip()), "missing scene")
    projection = {key: row[key] for key in ("line", "situation", "units") if key in row}
    facts = row.get("facts")
    projection["facts"] = [{**fact, "holder": fact.get("holder") or None}
                           for fact in facts if isinstance(fact, dict)] if isinstance(facts, list) else []
    if isinstance(row.get("positions"), str) and row["positions"]:
        projection["positions"] = row["positions"]
    for field, key, value in (("states", "actor", "state"), ("evidence", "id", "quote")):
        items = row.get(field)
        projection[field] = {item[key]: item[value] for item in items
                             if isinstance(item, dict) and isinstance(item.get(key), str)
                             and isinstance(item.get(value), str)} if isinstance(items, list) else {}
    patch = {}
    if isinstance(row.get("patch"), list):
        for entry in row["patch"]:
            try:
                field = entry["field"]
                if field in PROJECTION_FIELDS and field not in patch:
                    patch[field] = _value(entry["value_json"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    projection["delta"] = patch
    return {"scene": scene, "projection": projection}


WRITER = ("record_scene", "Верни окончательную сцену по current_scene до stop_at с завершающей строкой **Ход Шики.** и её фактические изменения.",
          WRITER_SCHEMA, _writer_data)

WRITER_LOOKUP = ("read_memory", "Read accepted primary scenes and current NPC or Shiki cards. "
                 "Use only if a material fact or past relationship is missing; batch all questions. "
                 "Use a precise query, explicit source IDs, actor IDs; for a history of relationships or "
                 "context before/after an event ask for that explicitly. Navigation is not NPC knowledge.",
                 _object({"query": _STRING, "turns": _STRINGS, "actors": _STRINGS}), lambda row: row)


PEER_QUERY = _object({"target": {"type": "string", "enum": ["keeper", "gpt"]},
                      "query": _STRING, "turns": _STRINGS, "actors": _STRINGS})
PEER_LOOKUP = ("consult_peer", "Ask a colleague only about an unresolved material memory or arbitration question. "
               "Keeper interprets evidence; GPT resolves objective outcomes. Neither approves the prose.",
               PEER_QUERY, lambda row: row)
ADVICE = ("record_advice", "Return a short source-grounded answer, not a scene or state change.",
          _object({"answer": _STRING, "uncertainty": _STRING, "sources": _STRINGS}), lambda row: row)


class PeerQuestion(RuntimeError):
    """The chat participant is the actual GPT, not a simulated API model."""
    def __init__(self, sender, question):
        self.sender, self.question = sender, question
        super().__init__("Peer consultation needed")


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


def _validate_schema(value, schema):
    """Check the closed contract locally: Ultra does not enforce response_format."""
    kind = schema.get("type")
    options = kind if isinstance(kind, list) else [kind]
    checks = {"object": isinstance(value, dict), "array": isinstance(value, list),
              "string": isinstance(value, str), "null": value is None,
              "boolean": type(value) is bool, "integer": type(value) is int}
    require(any(checks.get(option, False) for option in options), "Wrong response field type")
    if "enum" in schema:
        require(value in schema["enum"], "Response value outside enum")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        require(set(schema.get("required", ())) <= set(value), "Missing response fields")
        if schema.get("additionalProperties") is False:
            require(set(value) <= set(props), "Unexpected response fields")
        for key in set(value) & set(props):
            _validate_schema(value[key], props[key])
    if isinstance(value, list):
        require(schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)),
                "Response array outside bounds")
        if "items" in schema:
            for item in value:
                _validate_schema(item, schema["items"])


def _keeper_answer(response, schema, *, consult=False):
    """Accept the requested function or an equally valid JSON object, never prose."""
    choice = response["choices"][0]
    calls = choice["message"].get("tool_calls") or []
    if calls:
        require(choice.get("finish_reason") in ("tool_calls", "stop")
                and len(calls) == 1, "Incomplete keeper response")
        function = calls[0]["function"]
        require(function.get("name") == "record_keeper_result", "Unexpected keeper function")
        value = object_response(function["arguments"])
    else:
        value = Models._content(response, "keeper")
    if consult:
        value.setdefault("peer_question", "")
        value.setdefault("peer_target", "writer" if value["peer_question"] else "none")
    _validate_schema(value, schema)
    return value


def _with_answer(data, **answer):
    # A lookup supplements the history. It cannot replace the final decision.
    if "current_scene" not in data:
        return {**data, **answer}
    return {**{k: v for k, v in data.items() if k != "current_scene"}, **answer,
            "current_scene": data["current_scene"]}


class Models:
    def __init__(self, emit=None, *, opener=None, timeout=None, call_limits=None, game_only=False):
        self.emit = emit
        self.game_only = game_only
        self.opener = opener or urllib.request.build_opener(NoRedirect())
        self.timeout = timeout
        self.calls = {role: 0 for role in ROUTES}
        if call_limits is None:
            call_limits = {role: int(os.environ["NPR_MAX_" + role.upper() + "_CALLS"])
                           for role in ROUTES if os.getenv("NPR_MAX_" + role.upper() + "_CALLS")}
        require(set(call_limits) <= set(ROUTES) and all(type(n) is int and n > 0 for n in call_limits.values()),
                "Invalid provider call budget")
        self.call_limits = dict(call_limits)

    def call(self, role, stage, prompt, data, *, deliberate=False, memory_lookup=None, peer_lookup=None):
        require(role in ROUTES, "Unsupported remote role")
        if self.game_only and role != "writer":
            raise ProviderUnavailable(role, "Remote keeper disabled in live game")
        if role == "writer":
            require(stage in ("write", "advise", "archive_study") and not deliberate, "The writer uses prose, peer advice or archive study")
        # Keep native tool exchange for both live modes. A straightforward
        # continuation needs prose and editing, not a long hidden deliberation.
        native_exchange = self.game_only and role == "writer" and stage == "write"
        routine = native_exchange and data.get("routine_continuation") is True
        creative_thinking = native_exchange and not routine
        shared_wire = native_exchange and isinstance(data.get("shared_game_context"), dict)
        if role == "writer" and stage == "write":
            from .writer_context import pack, WIRE_GUIDE, pack_lookup
            original = data
            data = pack(data)
            if shared_wire:
                # The static rule prefix stays byte-identical across turns.
                prompt += "\n\n" + WIRE_GUIDE
                if routine:
                    prompt += "\nТекущая ситуация уже разрешена арбитром. Пиши и редактируй сцену непосредственно; не реконструируй всю историю без конкретного пробела."
            if self.emit and data is not original:
                self.emit({"stage": "writer_wire",
                           "original_bytes": len(dumps(original).encode("utf-8")),
                           "packed_bytes": len(dumps(data).encode("utf-8")),
                           "reference_bytes": len(dumps(data["literary_reference"]).encode("utf-8")),
                           "system_bytes": len(prompt.encode("utf-8")),
                           "routine": routine,
                           "sections_bytes": {k: len(dumps(v).encode("utf-8")) for k, v in data.items()}})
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
            "stream": False,
        }
        # Leave prose length to the writer/provider. The old 3200-token
        # envelope truncated complete actions followed by their projections.
        if stage != "write":
            body["max_tokens"] = 9000 if stage in ("archive_study", "archive_audit", "scene_review") else (9500 if deliberate else 3200)
        if role == "keeper":
            body["provider"] = {"allow_fallbacks": False, "only": ["nvidia"],
                                "max_price": ZERO_PRICE, "require_parameters": True}
            keeper_schema = _keeper_format(stage, data, consult=peer_lookup is not None)["json_schema"]["schema"]
            body["tools"] = [{"type": "function", "function": {
                "name": "record_keeper_result", "description": "Return the complete validated result for this task.",
                "parameters": keeper_schema}}]
            body["tool_choice"] = {"type": "function", "function": {"name": "record_keeper_result"}}
            body["messages"][0]["content"] = prompt + "\nВерни результат через record_keeper_result."
            # Review must reason rather than simply return an empty verdict.
            think = deliberate or stage in ("scene_review", "recall", "archive_study", "archive_audit")
            body["reasoning"] = {"exclude": True, **({"max_tokens": 2048} if think else {"enabled": False})}
        else:
            body["thinking"] = {"type": "enabled" if creative_thinking else "disabled"}
            if creative_thinking:
                body["reasoning_effort"] = "high"
            tool = ARCHIVE_STUDY if stage == "archive_study" else (ADVICE if stage == "advise" else WRITER)
        if tool:
            # The function is an output envelope; it cannot execute code or change state.
            name, description, schema, _ = tool
            body["tools"] = [{"type": "function", "function": {
                "name": name, "description": description, "strict": True, "parameters": schema}}]
            body["tool_choice"] = {"type": "function", "function": {"name": name}}
            optional = []
            if stage == "write" and memory_lookup is not None:
                optional.append(WRITER_LOOKUP)
            if stage == "write" and peer_lookup is not None:
                optional.append(PEER_LOOKUP)
            for lookup_name, lookup_description, lookup_schema, _ in optional:
                body["tools"].append({"type": "function", "function": {"name": lookup_name,
                                      "description": lookup_description, "strict": True,
                                      "parameters": lookup_schema}})
            if optional:
                body["tool_choice"] = "auto"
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
                answer = _keeper_answer(response, keeper_schema, consult=stage == "recall" and peer_lookup is not None)
                question = answer.pop("peer_question", "")
                target = answer.pop("peer_target", "writer")
                if stage == "recall" and peer_lookup is not None and target == "gpt" and isinstance(question, str) and question.strip():
                    # GPT receives the question in the ordinary prepare packet;
                    # no second prepare or round trip just to ask it.
                    answer["question_for_gpt"] = question[:1200]
                    return answer
                if target == "writer" and stage == "recall" and peer_lookup is not None and isinstance(question, str) and question.strip():
                    try:
                        advice = peer_lookup({"target": "writer", "query": question,
                                              "turns": [], "actors": []})
                        if advice.get("status") == "answered":
                            return self.call(role, stage, prompt, {**data, "peer_advice": advice,
                                              "prior_facts": answer.get("facts", [])},
                                             deliberate=deliberate)
                    except (ProviderUnavailable, ValueError, KeyError, TypeError):
                        pass
                return answer
            if stage == "write" and (memory_lookup is not None or peer_lookup is not None):
                calls = response["choices"][0]["message"].get("tool_calls") or []
                callbacks = {WRITER_LOOKUP[0]: (WRITER_LOOKUP, memory_lookup),
                             PEER_LOOKUP[0]: (PEER_LOOKUP, peer_lookup)}
                results = {}
                base_data = data
                while calls and all(c["function"]["name"] in callbacks for c in calls):
                    # Some providers batch several tool calls into one answer.
                    # Preserve new leads across requests. A repeated batch
                    # supplies no new information and must not loop forever.
                    previous = len(results)
                    tool_messages = []
                    for item in calls:
                        selected = item["function"]["name"]
                        lookup_tool, callback = callbacks[selected]
                        require(callback is not None, "Unavailable consultation channel")
                        single = {"choices": [{"finish_reason": response["choices"][0]["finish_reason"],
                                               "message": {"tool_calls": [item]}}]}
                        lookup = self._tool_content(single, role, lookup_tool)
                        signature = (selected, json.dumps(lookup, sort_keys=True))
                        if signature in results:
                            if native_exchange:
                                tool_messages.append({"role": "tool", "tool_call_id": item["id"],
                                                      "content": dumps(results[signature]["result"])})
                            continue
                        lookup_start = time.monotonic()
                        try:
                            result = callback(lookup)
                        except ValueError:
                            # An invalid optional search pointer is not a failure
                            # of the HTTP envelope. Never swallow a GPT question.
                            if selected != WRITER_LOOKUP[0]:
                                raise
                            result = {"status": "invalid_lookup", "sources": {},
                                      "missing_turns": lookup.get("turns", [])}
                        # Reference literal values in the initial input only,
                        # never unverified source IDs or summaries.
                        if shared_wire:
                            result = pack_lookup(result, base_data)
                        results[signature] = {"request": lookup, "result": result}
                        if native_exchange:
                            tool_messages.append({"role": "tool", "tool_call_id": item["id"],
                                                  "content": dumps(result)})
                        if self.emit:
                            self.emit({"stage": "writer_lookup_local" if selected == WRITER_LOOKUP[0]
                                       else "writer_peer_wait",
                                       "seconds": round(time.monotonic() - lookup_start, 3)})
                    self._emit("writer_memory" if selected == WRITER_LOOKUP[0] else "peer_consultation",
                               role, model, deliberate, start, usage, "ok")
                    if len(results) == 1:
                        data = _with_answer(base_data, memory_result=next(iter(results.values()))["result"])
                    else:
                        data = _with_answer(base_data, memory_results=list(results.values()))
                    if native_exchange:
                        message = response["choices"][0]["message"]
                        prior = {"role": "assistant", "content": message.get("content") or "",
                                 "tool_calls": calls}
                        if creative_thinking:
                            prior["reasoning_content"] = message.get("reasoning_content") or ""
                        body["messages"].append(prior)
                        body["messages"].extend(tool_messages)
                    else:
                        body["messages"][1]["content"] = dumps(data)
                    if len(results) == previous:
                        body["tools"] = body["tools"][:1]
                        body["tool_choice"] = {"type": "function", "function": {"name": tool[0]}}
                    request = urllib.request.Request(url, dumps(body).encode("utf-8"), request.headers)
                    start = time.monotonic()
                    response = self._send(request, role)
                    usage = response.get("usage") or {}
                    calls = response["choices"][0]["message"].get("tool_calls") or []
                    if len(results) == previous:
                        break
                if not calls:
                    # An auto-tool provider may answer in prose. Request the
                    # same scene in the agreed envelope, not a new arbitration.
                    content = response["choices"][0]["message"].get("content")
                    if content and response["choices"][0].get("finish_reason") == "stop":
                        try:
                            raw = self._content(response, role)
                        except ProviderUnavailable:
                            pass
                        else:
                            if isinstance(raw, dict) and isinstance(raw.get("scene"), str) and raw["scene"].strip():
                                return _writer_data(raw)
                    self._emit("writer_envelope_retry", role, model, deliberate, start, usage, "ok")
                    if native_exchange:
                        message = response["choices"][0]["message"]
                        prior = {"role": "assistant", "content": content or ""}
                        if creative_thinking:
                            prior["reasoning_content"] = message.get("reasoning_content") or ""
                        body["messages"].append(prior)
                        body["messages"].append({"role": "user", "content":
                            "Сохрани написанную сцену и верни её через record_scene."})
                    else:
                        body["messages"][1]["content"] = dumps({**data, "draft": content or ""})
                    body["tools"] = body["tools"][:1]
                    body["tool_choice"] = {"type": "function", "function": {"name": tool[0]}}
                    request = urllib.request.Request(url, dumps(body).encode("utf-8"), request.headers)
                    start = time.monotonic()
                    response = self._send(request, role)
                    usage = response.get("usage") or {}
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
                # Start a fresh request for a malformed final envelope; no
                # unfinished tool exchange is carried into this repair.
                body["messages"] = [body["messages"][0], {"role": "user", "content": dumps(repair)}]
                body["messages"][0]["content"] = (prompt + "\nИсправь только структуру вызова. "
                    "Сохрани сцены и исход. Соблюдай JSON-экранирование строковых значений.")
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
        limit = self.call_limits.get(role)
        if limit is not None and self.calls[role] >= limit:
            raise ProviderUnavailable(role, "configured turn call budget exhausted")
        self.calls[role] += 1
        started = time.monotonic()
        usage, ok = {}, False
        try:
            with self.opener.open(request, timeout=self.timeout or (240 if role == "writer" and self.game_only else 120 if role == "writer" else 40)) as response:
                raw = response.read(MAX_REPLY + 1)
            require(len(raw) <= MAX_REPLY, "oversize reply")
            result = object_response(raw)
            usage = result.get("usage") or {}
            ok = True
            return result
        except urllib.error.HTTPError as error:
            raise ProviderUnavailable(role, f"http {error.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ProviderUnavailable(role, "transport timeout or failure") from None
        finally:
            if self.emit:
                counts = {k: v for k, v in usage.items() if k in {
                    "prompt_tokens", "completion_tokens", "total_tokens",
                    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"}
                          and type(v) is int and v >= 0} if isinstance(usage, dict) else {}
                if role == "keeper" and ok and isinstance(usage, dict) and usage.get("cost") == 0:
                    counts["cost_usd_reported"] = 0
                self.emit({"stage": "provider_call", "role": role, "model": ROUTES[role][2],
                           "attempt": self.calls[role], "status": "ok" if ok else "error",
                           "seconds": round(time.monotonic() - started, 3), **counts})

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
            missing = schema["properties"].keys() - arguments.keys()
            if name != "record_scene":
                require(not missing, "missing " + ", ".join(sorted(missing)))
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

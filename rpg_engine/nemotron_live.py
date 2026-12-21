"""Opt-in live GM: Nemotron 3 Ultra is the only generative model.

Reuse the existing local preparation, mechanical admission, memory and CAS.
The free NVIDIA route is pinned; there is no GPT/DeepSeek/paid fallback.
"""
from __future__ import annotations

import json
import os
import urllib.request
import urllib.error
from decimal import Decimal
from time import monotonic

from . import agent_api as api, project_context, player_gate
from .turn_agents import Turn, ReviewDraft
from .overlay import blob_sha

MODEL = api.KEEPER
MODE = "nemotron-3-ultra"
ROLES = dict.fromkeys(("arbiter", "writer", "keeper"), MODEL)
URL = "https://openrouter.ai/api/v1/chat/completions"
OVERRIDE = ("АКТУАЛЬНОЕ РЕШЕНИЕ ИГРОКА 21.12.2026: в этом режиме ты Nemotron 3 Ultra, "
            "единственный ведущий, арбитр, литературный автор и хранитель. Старые указания "
            "о GPT/DeepSeek и обмене с ними не действуют только в данном режиме. "
            "Все правила мира, литературы, памяти, времени, воли игрока и сохранения действуют. "
            "Не проси GPT принять решение и не раскрывай служебные планы в сцене.")
ARBITRATION = ("record_arbitration", "Return the complete arbitration object as a JSON string.",
               api._object({"arbitration_json": {"type": "string"}}),
               lambda row: api.object_response(row["arbitration_json"]))
PROBE = ("record_probe", "Return the requested test marker.", api._object({"marker": {"type": "string"}}),
         lambda row: row)

class UltraModels(api.Models):
    def __init__(self, emit=None, **kwargs):
        super().__init__(emit, timeout=120, call_limits={"keeper": 8}, **kwargs)

    def _invoke(self, stage, prompt, data, tool, lookup=None):
        key = os.getenv("OPENROUTER_API_KEY")
        if not key:
            raise api.ProviderUnavailable(stage, "missing OPENROUTER_API_KEY")
        options = [tool] + ([api.WRITER_LOOKUP] if lookup is not None else [])
        messages = [{"role": "system", "content": OVERRIDE + "\n\n" + prompt + "\n\n" + OVERRIDE},
                    {"role": "user", "content": api.dumps(data)}]
        lookups = set()
        for attempt in range(4):
            body = {
                "model": MODEL, "messages": messages, "stream": False,
                "provider": {"only": ["nvidia"], "allow_fallbacks": False,
                             "max_price": api.ZERO_PRICE, "require_parameters": True},
                "reasoning": {"exclude": True, "max_tokens": 4096} if stage != "probe" else {"exclude": True, "enabled": False},
                "max_tokens": 18000 if stage != "probe" else 3200,
                "tools": [{"type": "function", "function": {"name": name,
                           "description": desc, "parameters": schema}}
                          for name, desc, schema, _ in options],
                "tool_choice": "auto" if len(options) > 1 else
                    {"type": "function", "function": {"name": tool[0]}},
            }
            req = urllib.request.Request(URL, api.dumps(body).encode("utf-8"),
                       {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            tick = monotonic()
            if stage == "probe":
                # The probe contains only a harmless marker; surface a bounded
                # provider diagnostic without ever logging keys or game data.
                try:
                    with self.opener.open(req, timeout=60) as reply:
                        response = api.object_response(reply.read(api.MAX_REPLY + 1))
                except urllib.error.HTTPError as error:
                    try:
                        detail = json.loads(error.read(4096)).get("error", {})
                        message = str(detail.get("message", "")).replace(key, "[redacted]")[:280]
                    except (ValueError, TypeError, AttributeError):
                        message = ""
                    raise api.ProviderUnavailable(stage, f"http {error.code}: {message}") from None
                except (urllib.error.URLError, TimeoutError, OSError):
                    raise api.ProviderUnavailable(stage, "transport timeout or failure") from None
            else:
                response = self._send(req, "keeper")
            if response.get("model") not in {MODEL, "nvidia/nemotron-3-ultra-550b-a55b-20260604:free"}:
                raise api.ProviderUnavailable(stage, "unexpected model identity")
            usage = response.get("usage") or {}
            if usage.get("cost") is not None and Decimal(str(usage["cost"])) != 0:
                raise api.ProviderUnavailable(stage, "nonzero usage on free route")
            self._emit(stage, "keeper", MODEL, True, tick, usage, "ok")
            try:
                calls = response["choices"][0]["message"].get("tool_calls") or []
                if not calls:
                    raw = self._content(response, stage)
                    api._validate_schema(raw, tool[2])
                    return tool[3](raw)
                if len(calls) == 1 and calls[0]["function"]["name"] == tool[0]:
                    return self._tool_content(response, stage, tool)
                if lookup is None or any(c["function"]["name"] != api.WRITER_LOOKUP[0] for c in calls):
                    raise api.ProviderUnavailable(stage, "unexpected tool call")
                results = []
                for item in calls:
                    request = api.object_response(item["function"]["arguments"])
                    api._validate_schema(request, api.WRITER_LOOKUP[2])
                    signature = api.dumps(request)
                    if signature not in lookups:
                        lookups.add(signature)
                        try:
                            result = lookup(request)
                        except (ValueError, KeyError, TypeError):
                            result = {"status": "unavailable", "sources": {}}
                        results.append({"request": request, "result": result})
                messages.append({"role": "user", "content": api.dumps({"local_memory_results": results,
                    "instruction": "Учти результаты локального поиска и верни окончательную запись."})})
                if not results or attempt >= 2:
                    options = [tool]
            except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
                raise api.ProviderUnavailable(stage, "invalid structured Ultra response") from None
        raise api.ProviderUnavailable(stage, "Ultra lookup budget exhausted")

    def choose(self, prompt, data):
        return self._invoke("arbitration", prompt, data, ARBITRATION)

    def call(self, role, stage, prompt, data, *, deliberate=False, memory_lookup=None, peer_lookup=None):
        if role != "writer" or stage != "write":
            raise api.ProviderUnavailable(role, "only Ultra arbitration and writing are enabled")
        # No peer model: optional memory requests are local deterministic reads.
        return self._invoke("write", prompt, data, api.WRITER, lookup=memory_lookup)

    def probe(self):
        # A plain minimal completion isolates availability from tool support.
        key = os.getenv("OPENROUTER_API_KEY")
        if not key:
            raise api.ProviderUnavailable("probe", "missing OPENROUTER_API_KEY")
        body = {"model": MODEL, "messages": [{"role": "user", "content": "Reply with exactly NPR_ULTRA_OK"}],
                "max_tokens": 1024, "provider": {"only": ["nvidia"], "allow_fallbacks": False,
                                               "max_price": api.ZERO_PRICE}}
        req = urllib.request.Request(URL, api.dumps(body).encode("utf-8"),
                    {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=90) as reply:
                response = api.object_response(reply.read(api.MAX_REPLY + 1))
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read(8192)).get("error", {})
                # Only expose diagnostic data for this harmless probe.
                message = str(detail.get("message", ""))
                metadata = detail.get("metadata") or {}
                message += " " + str(metadata.get("raw", ""))[:500]
                message = message.replace(key, "[redacted]")[:650]
            except (ValueError, TypeError, AttributeError):
                message = ""
            raise api.ProviderUnavailable("probe", f"http {error.code}: {message}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise api.ProviderUnavailable("probe", "transport timeout or failure") from None
        actual = response.get("model", "")
        if actual not in {MODEL, "nvidia/nemotron-3-ultra-550b-a55b-20260604:free"}:
            raise api.ProviderUnavailable("probe", "unexpected model identity: " + str(actual)[:140])
        usage = response.get("usage") or {}
        if usage.get("cost") is not None and Decimal(str(usage["cost"])) != 0:
            raise api.ProviderUnavailable("probe", "nonzero usage on free route")
        message = response["choices"][0]["message"].get("content") or ""
        api.require("NPR_ULTRA_OK" in message, "Unexpected probe marker")
        return {"status": "advice", "roles": ROLES,
                "advice": {"status": "answered", "model": MODEL, "marker": "NPR_ULTRA_OK"}}


def play(body, state, pins_dir, pins, emit, *, models=None):
    from . import chat_bridge as bridge, scene_host as gitio
    api.require(set(body) <= {"model", "basis", "player", "new_chat", "until", "direction"}
                and body.get("model") == MODE, "Invalid Ultra play request")
    player = body["player"]
    bridge._player_input(player)
    raw = gitio._turn(state, "HEAD")
    prior = json.loads(raw)
    submission = api.sha_text(api.dumps({"model": MODEL, **body}))
    if (prior.get("review") or {}).get("submission") == submission:
        return {"status": "saved", "id": prior["id"], "gm": prior["gm"],
                "content_sha": blob_sha(raw), "roles": ROLES}
    if blob_sha(raw) != body["basis"]:
        raise gitio.Conflict("Ultra predecessor changed")
    ctx = bridge._context(state, pins_dir, pins, local_only=True)
    models = models or UltraModels(emit)
    # The same model receives all adjudication context; no GPT-supplied outcome.
    extra = ctx.payload(player)
    flow = Turn(ctx, models, player, new_chat=body.get("new_chat", False), emit=emit)
    packet = flow.prepare(until=body.get("until"), recall="local")
    world = ctx.world
    data = {"player": player, "units": player_gate.units(player), "prepared": packet,
            "game": project_context.snapshot(ctx), "relevant_memory": extra,
            "world": {k: world[k] for k in ("scene", "cast", "things", "injuries", "_fight",
                       "_will", "offscreen", "threads", "obligations", "plot") if k in world},
            "chapter": json.loads(ctx.plan["content"]) if ctx.plan else None,
            "direction": body.get("direction", "")}
    prompt = (project_context.instructions(ctx.nxt) + "\n\n"
              "Разреши текущий ход сам. Верни record_arbitration с arbitration_json, "
              "содержащим объект {at,place,d:{scene:{present,positions}},visible:{outcome,author_context},"
              "decision:{result,change,acts,cause,interventions,disclosures}}. "
              "Доступны необязательные interruption и event_background по правилам. "
              "Учитывай NEXT.dice по порядку, стоимость чакры, инвентарь, знания, сроки, "
              "открытую реакцию. До необратимого попадания оставляй окно. "
              "Не добавляй сознательных решений Шики. Не превращай установленный факт в новый бросок. "
              "direction — только актуальное внеигровое указание игрока о темпе, не реплика Шики. "
              "Если указано until, не выходи за этот срок. Скрытые обстоятельства отдели от visible. "
              "События главы не гарантируют контакт; доставляй сведения только по реальному каналу.")
    try:
        decision = models.choose(prompt, data)
        visible = flow.arbitrate(decision)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        # One mechanical repair by the same model, before any prose.
        decision = models.choose(prompt, {**data, "prior_error": str(error)[:700],
                                          "prior_proposal": locals().get("decision")})
        visible = flow.arbitrate(decision)
    try:
        accepted = flow.write(visible, writer_effort="deep")
    except ReviewDraft as draft:
        draft.capsule = bridge._capsule(flow, pins, bridge._state_fingerprint(state), False)
        draft.submission = submission
        raise
    accepted["review"]["submission"] = submission
    accepted["review"]["author_model"] = MODEL
    accepted["review"]["model_roles"] = ROLES
    capsule = bridge._capsule(flow, pins, bridge._state_fingerprint(state), False)
    result = bridge._publish_or_keep_draft(state, pins_dir, capsule, accepted, models, emit)
    return {**result, "roles": ROLES}

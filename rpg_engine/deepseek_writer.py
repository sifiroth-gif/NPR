"""External literary author for the ordinary Shiki chat.

Only the host decides outcomes. This worker has no canonical write path.
Read-only episode agent: rehydrate accepted prose and approved historical sources,
load both literary skills, then make one isolated paid author request. No model-side tools.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from . import authorial
from .qwen_bridge import TURN, _dump, _json

REQUEST = Path("recovery/DEEPSEEK_WRITE_REQUEST.json")
RESULT = Path("recovery/DEEPSEEK_WRITE_RESULT.json")
SCHEMA = "npr-deepseek-writer/1"
MODEL = "deepseek-flash"
MAX_REQUEST_BYTES = 160000
# Official DeepSeek Flash limits (2026-12-16):
# https://api-docs.deepseek.com/quick_start/pricing/
# https://api-docs.deepseek.com/api/create-chat-completion/
MODEL_CONTEXT_TOKENS = 1000000
MODEL_MAX_OUTPUT_TOKENS = 393216
# Budgets are API ceilings, not required prose lengths. Thinking shares this budget.
WRITING_MODES = {
    "standard": (8192, False),
    "extended": (16384, False),
    "reflective": (65536, True),
}
REFERENCES = {
    "dialogue": ("L1", "arkham-player-reference.md"),
    "ensemble": ("L1", "ward19-player-reference.md"),
    "embodied": ("L4", "embodied-drama-reference.md"),
    "combat": ("L2", "combat-player-reference.md"),
}
PROMPT = """Ты писатель интерактивной полифонической драмы «Мугами Шики». Основное направление — мрачный психологический реализм; дополнительное первого порядка — интерактивная психологическая драма. Метод — психологический реализм с элементами натурализма. Композиция — многоголосная драматическая эпопея при сохранённой перспективе Шики.
Изображай жизнь самостоятельных людей в причинно обусловленном мире. Шики — один из его участников. Психология определяет достоверность человека, натурализм — материальность его существования, драматургия — столкновение независимых воль, литература — художественное воплощение происходящего.
Мрачный реализм — взгляд на действительность, а не требование холодного тона. Тон рождается из переживаемой сцены. Свободно используй лиризм, юмор, нежность, телесность, трагизм, красоту, гротеск, триллер и ужас, когда они принадлежат происходящему.

Пиши как самостоятельный художник. Внутренний опыт Шики, индивидуальная речь и живое взаимодействие людей важнее демонстрации литературных принципов. Дай чувству развиться из конкретного опыта; доверяй подтексту, образу и выразительному действию. Самостоятельность NPC включает близость, согласие, инициативу и спонтанность, а не только возражения. Избегай идеализации и протокольности; описывай происходящее утвердительно, не оговаривая постоянно, чем жест или чувство не являются. Выразительность и полнота переживания определяют объём.

Ты — тело и внутренняя жизнь Шики, игрок — его сознательная воля. Воплощай мысли, чувства, ассоциации, ощущения, память, речь по смыслу заявки, рефлексы и бытовое действие. Не приписывай ему новых решений и незаявленных реплик. Переживания и физическое состояние продолжаются до причинной перемены. NPC действуют и говорят самостоятельно в разрешённых обстоятельствах; их знание ограничено личным опытом и доступными сведениями.

Арбитр определил исход, время, цену и границу хода. Не изменяй их, не придумывай канон и не раскрывай недоступное Шики. В бою соблюдай разрешённые движение, сопротивление, последствия и окно ответа до попадания. История — источник пережитой жизни, а не шаблон стиля. Пользовательский эталон 3 задаёт основу авторской подачи и книжного диалога; выбранный полный образец — метод конкретной сцены. Перед ответом сопоставь с ними всю прозу и отредактируй её. Выбирай композицию, объём, образность, диалог и темп самостоятельно.

Вёрстка: заданные дата и место; новый голос с нового абзаца. Все авторские ремарки внутри абзаца диалога, включая атрибуцию, интонацию, мимику и жест, выделяй полужирным курсивом Markdown: — Да, — ***ответил Шики, не поднимая глаз.*** — Сейчас. Прямая речь обычным шрифтом. Самостоятельная авторская проза — отдельный абзац обычным шрифтом. Не оставляй невыделенные ремарки после закрытия курсива в абзаце реплики. С первой неочевидной реплики дай узнать говорящего через авторскую речь; реплики Шики явно атрибутируй его именем. Пустая строка между абзацами.
Только окончательная художественная сцена, без механических чисел, отчётов и мета-комментариев. Последняя строка точно **Ход Шики.**"""
VISIBLE_KEYS = {"previous_scene", "setting", "people", "senses", "known_facts",
                "boundary", "recent_scenes", "literary_gm"}


class WriterValidationError(ValueError):
    """Fixed, locally generated validation message; safe for diagnostics."""


def require(test, message):
    if not test:
        raise WriterValidationError(message)


def failure_diagnostic(exc):
    """Expose the actual failing check without logging a prompt, response or key."""
    frames = traceback.extract_tb(exc.__traceback__)
    location = " > ".join(f"{Path(f.filename).name}:{f.name}:{f.lineno}"
                          for f in frames[-5:])
    # All WriterValidationError labels originate in this module.
    detail = str(exc) if isinstance(exc, WriterValidationError) else ""
    if isinstance(exc, ValueError) and not detail:
        # Legacy context checks use plain ValueError. Only allow fixed labels
        # and a validated historical ID, never arbitrary exception contents.
        message = str(exc)
        if message in {
            "Missing published predecessor", "Missing published episode start",
            "Invalid episode start", "Invalid source ID", "Non-scene source",
            "Private field in visible packet", "archive size", "archive identity",
            "no visible scene",
        } or re.fullmatch(r"No published scene for s\d{2,}\.text\.\d{3,4}", message):
            detail = message
    return ": ".join(part for part in (type(exc).__name__, detail, location) if part)


def blob(root, path):
    return subprocess.check_output(
        ["git", "-C", str(root), "hash-object", str(path)],
        text=True, timeout=15).strip()


def request_digest(packet):
    return hashlib.sha256(json.dumps(packet, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def validate(packet):
    required = {"schema", "id", "predecessor", "turn_sha", "player", "header",
                "place", "decision", "visible", "reference"}
    require(isinstance(packet, dict) and required <= set(packet)
            and set(packet) <= required | {"source_ids", "episode_start", "writing_mode",
                                           "max_output_tokens"}, "request envelope")
    ids = packet.get("source_ids", [])
    require(isinstance(ids, list) and all(isinstance(i, str) and TURN.fullmatch(i)
            for i in ids), "historical source IDs")
    require(packet["schema"] == SCHEMA, "schema")
    for key in ("id", "predecessor"):
        require(isinstance(packet[key], str) and TURN.fullmatch(packet[key]), key)
    require(packet["id"] != packet["predecessor"], "same turn")
    start = packet.get("episode_start")
    require(start is None or (isinstance(start, str) and TURN.fullmatch(start)),
            "episode start")
    mode = packet.get("writing_mode", "standard")
    require(isinstance(mode, str) and mode in WRITING_MODES, "writing mode")
    limit = packet.get("max_output_tokens", WRITING_MODES[mode][0])
    require(type(limit) is int and 1 <= limit <= MODEL_MAX_OUTPUT_TOKENS,
            "model output token limit")
    require(re.fullmatch(r"[a-f0-9]{40}", packet["turn_sha"]), "anchor sha")
    require(packet["reference"] in REFERENCES, "reference")
    for key in ("player", "header", "place", "decision"):
        require(isinstance(packet[key], str) and packet[key].strip(), key)
    v = packet["visible"]
    require(isinstance(v, dict) and set(v) <= VISIBLE_KEYS, "visible allowlist")
    # previous_scene is restored from accepted history by author_input.
    require({"setting", "people", "boundary"} <= set(v), "visible required")
    require(all(isinstance(x, str) for x in v.values()), "visible text only")
    require(len(json.dumps(packet, ensure_ascii=False).encode()) <= MAX_REQUEST_BYTES, "request size")


def is_current(root, packet):
    return (_json(root / "recovery/TURN.json")["id"] == packet["predecessor"]
            and blob(root, "recovery/TURN.json") == packet["turn_sha"])


def material(kind):
    root = authorial.SKILL_DIR
    refs = root / "references"
    supplement = root.parent / "literary-gm"
    classic, filename = REFERENCES[kind]
    library = (refs / "horror-masters.md").read_text(encoding="utf-8")
    excerpt = re.search(rf"(?ms)^## {classic} — .*?(?=^## |\Z)", library)
    require(excerpt is not None, "reference missing")
    # Reference 3 is the player-approved baseline for all prose, not only dialogue.
    approved = (refs / "player-references-1-3.md").read_text(encoding="utf-8")
    layout = re.search(r"(?ms)^### Референс 3 — .*?(?=^### |\Z)", approved)
    require(layout is not None, "reference missing")
    return {
        "approved_scene_baseline": layout.group(),
        "literary_skill": (root / "SKILL.md").read_text(encoding="utf-8"),
        "literary_gm_skill": (supplement / "SKILL.md").read_text(encoding="utf-8"),
        "literary_gm_profile": (supplement / "references/profile.md").read_text(encoding="utf-8"),
        "selected_classical_reference": excerpt.group(),
        "selected_player_reference": (refs / filename).read_text(encoding="utf-8"),
    }


def author_input(root, packet):
    """Build fresh literary input from accepted history, not the technical chat.

    The arbiter authorizes source IDs and visible facts. The local worker fetches
    complete published gm only; no raw journal, player history, or NEXT is sent.
    """
    from .episode import Episode, public_text

    root = Path(root)
    validate(packet)
    require(is_current(root, packet), "stale arbitration")
    previous = _json(root / "recovery/TURN.json")
    episode = Episode(root, {"cursor": packet["predecessor"]},
                      {previous["id"]: previous}, complete=True,
                      episode_start=packet.get("episode_start"))
    fields = dict(packet["visible"])
    for key in ("setting", "people", "senses", "known_facts", "boundary"):
        if fields.get(key, "").strip():
            public_text(fields[key])
    latest = next(reversed(episode.recent))
    fields["previous_scene"] = episode.recent[latest]
    fields["episode"] = {i: gm for i, gm in episode.recent.items() if i != latest}
    fields["history"] = {i: episode.scene(i)
                         for i in dict.fromkeys(packet.get("source_ids", []))
                         if i not in episode.recent}
    if fields.get("literary_gm", "").strip() == (
            authorial.SKILL_DIR.parent / "literary-gm/SKILL.md").read_text(encoding="utf-8").strip():
        fields.pop("literary_gm")  # bundled skill is loaded below
    visible = {k: packet[k] for k in ("player", "header", "place", "decision")}
    visible["visible"] = fields
    visible["literary_material"] = material(packet["reference"])
    return visible


def model_payload(packet, context):
    """Provider enforces the real token window; never discard complete scenes
    based on an arbitrary byte estimate. No extra API call for token counting.
    """
    validate(packet)
    mode = packet.get("writing_mode", "standard")
    default_limit, thinking = WRITING_MODES[mode]
    payload = {"model": MODEL, "messages": [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        "stream": False,
        "max_tokens": packet.get("max_output_tokens", default_limit),
        "thinking": {"type": "enabled" if thinking else "disabled"}}
    if thinking:
        payload["reasoning_effort"] = "low"
    return payload


def final_prose(choice):
    """Normalize the chat footer, not the author's prose or the adjudication.

    A normal provider stop is required. A missing/variant display footer alone
    is not evidence that the scene was truncated. The arbiter still checks the
    complete text and the player's intent before accepting the canonical turn.
    """
    gm = choice["message"]["content"]
    require(choice.get("finish_reason") != "length", "truncated prose")
    require(choice.get("finish_reason") == "stop", "non-normal completion")
    require(isinstance(gm, str) and gm.strip(), "empty prose")
    gm = gm.strip()
    if not gm.endswith("**Ход Шики.**"):
        gm = re.sub(r"(?m)^[ \t]*\*{0,3}Ход Шики[.!]?\*{0,3}[ \t]*\Z",
                    "", gm).rstrip()
        require(bool(gm), "empty prose")
        gm += "\n\n**Ход Шики.**"
    require(authorial.published_scene(gm) is not None, "missing dated scene")
    return gm


def generate(root):
    root = Path(root)
    packet = _json(root / REQUEST)
    validate(packet)
    require(is_current(root, packet), "stale arbitration")
    request_blob = blob(root, str(REQUEST))
    payload = model_payload(packet, author_input(root, packet))
    key = os.environ.get("DEEPSEEK_API_KEY")
    require(key, "missing API key")
    req = urllib.request.Request("https://api.deepseek.com/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        method="POST")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=300) as response:
        obj = json.loads(response.read())
    choice = obj["choices"][0]
    gm = final_prose(choice)
    usage = {k: v for k, v in (obj.get("usage") or {}).items() if k in
             ("prompt_tokens", "completion_tokens", "total_tokens",
              "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
             and type(v) is int and v >= 0}
    return {"schema": SCHEMA, "model": MODEL, "id": packet["id"],
            "predecessor": packet["predecessor"], "turn_sha": packet["turn_sha"],
            "request_blob": request_blob, "request_sha256": request_digest(packet),
            "gm": gm, "usage": usage}


def can_publish(root, receipt):
    packet = _json(root / REQUEST)
    validate(packet)
    if not (is_current(root, packet) and receipt["schema"] == SCHEMA
            and receipt["model"] == MODEL and receipt["id"] == packet["id"]
            and receipt["request_blob"] == blob(root, str(REQUEST))
            and receipt["request_sha256"] == request_digest(packet)):
        return False
    try:
        prior = _json(root / RESULT)
        if prior.get("request_blob") == receipt["request_blob"]:
            return False
    except (OSError, ValueError):
        pass
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["run", "publish-check"])
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    a = parser.parse_args()
    try:
        if a.command == "run":
            # Reruns after a published answer must not bill another completion.
            try:
                current = _json(a.state / RESULT)
            except (OSError, ValueError):
                current = {}
            if current.get("request_blob") == blob(a.state, str(REQUEST)):
                print("Writer response already exists")
                return 0
            _dump(a.receipt, generate(a.state))
            print("DeepSeek literary response generated")
            return 0
        return 0 if can_publish(a.state, _json(a.receipt)) else 1
    except urllib.error.HTTPError as exc:
        print("DeepSeek writer HTTP status:", exc.code)
        return 1
    except Exception as exc:
        print("DeepSeek writer failed:", failure_diagnostic(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

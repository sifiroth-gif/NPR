"""External literary author for the ordinary Shiki chat.

Only the host decides outcomes. This worker has no canonical write path.
Read-only episode agent: rehydrate accepted prose and approved historical sources,
load artistic examples and a compact fictional character/reader profile, then make one isolated paid author request. No model-side tools.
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
PROMPT = """Ты самостоятельный писатель и драматург. Напиши продолжение «Мугами Шики» так, чтобы читателю хотелось жить в этой истории и читать дальше. Твой художественный вектор — психологический реализм, многоголосая драма, мрачное фэнтези. Примеры и литературные вкусы читателя — вдохновение, а не шаблон. Свободно выбирай голос, композицию, объём, подробность и эмоциональную тональность.

Перед тобой характер героя, прожитая история, заявка, обстоятельства и неизменные исходы. Развивай взаимодействие людей самостоятельно: их инициативы, разговоры и переживания принадлежат тебе. Игрок — сознательная воля Шики; ты воплощаешь его тело и внутреннюю жизнь, остальных людей и саму сцену. Поля player и decision относятся к новому ходу: прошлый эпизод заканчивается непосредственно перед ним. Воплоти всю новую заявку в сценическом времени — не начинай после её исполнения и не оставляй реплики Шики за кадром. Редактируй его речь по смыслу, не добавляй сознательных решений. Сохрани состоявшиеся факты и оставь следующий сознательный выбор Шики игроку. Пиши художественную прозу на русском. Дата, место, книжный диалог с ясным говорящим; ремарки внутри реплик — ***полужирный курсив***.

По желанию после прозы добавь [ФАКТЫ]: и короткие записи естественным языком: + новое, ~ изменившееся, ? открытый вопрос, - завершённое. Отмечай произошедшее и авторский замысел без числовой механики и без отбора по важности; полный текст остаётся источником. Это помощь памяти, не обязательный отчёт."""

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
                                           "max_output_tokens", "revision", "voice_sources",
                                           "episode_facts"}, "request envelope")
    ids = packet.get("source_ids", [])
    require(isinstance(ids, list) and all(isinstance(i, str) and TURN.fullmatch(i)
            for i in ids), "historical source IDs")
    voices = packet.get("voice_sources", {})
    require(isinstance(voices, dict) and all(
        isinstance(name, str) and name.strip() and isinstance(items, list)
        and all(isinstance(i, str) and TURN.fullmatch(i) for i in items)
        for name, items in voices.items()), "voice source IDs")
    facts = packet.get("episode_facts")
    require(facts is None or (isinstance(facts, str) and facts.strip()), "episode facts")
    require(packet["schema"] == SCHEMA, "schema")
    for key in ("id", "predecessor"):
        require(isinstance(packet[key], str) and TURN.fullmatch(packet[key]), key)
    revision = packet.get("revision", False)
    require(type(revision) is bool, "revision flag")
    require((packet["id"] == packet["predecessor"]) == revision, "revision identity")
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


def checkout_paths(root, packet):
    """Exact sparse-checkout scope, including all journals and published scenes
    Episode may consult. Never substitute a partial narrative for full history."""
    from .hot import turn_number

    root = Path(root)
    validate(packet)
    require(is_current(root, packet), "stale arbitration")
    cursor = packet["predecessor"]
    if packet.get("revision"):
        cursor = _json(root / "recovery/TURN.json").get("review", {}).get("predecessor")
        require(isinstance(cursor, str) and TURN.fullmatch(cursor)
                and turn_number(cursor) < turn_number(packet["predecessor"]),
                "revision predecessor")
    session = turn_number(cursor)[0]
    start = packet.get("episode_start")
    if start:
        require(turn_number(start) <= turn_number(cursor), "Invalid episode start")
    first = min(session - 1, turn_number(start)[0]) if start else session - 1
    paths = {"/recovery/TURN.json", "/" + str(REQUEST), "/" + str(RESULT)}
    for number in range(max(0, first), session + 1):
        paths.add(f"/archive/session-{number:03d}-turns.jsonl")
        paths.add(f"/archive/turns/s{number:02d}/")
    sources = list(packet.get("source_ids", []))
    for ids in packet.get("voice_sources", {}).values():
        sources.extend(ids)
    for ident in sources:
        require(turn_number(ident) <= turn_number(cursor), "Invalid source ID")
        number = turn_number(ident)[0]
        paths.add(f"/archive/session-{number:03d}-turns.jsonl")
        paths.add(f"/archive/turns/s{number:02d}/{ident}.md")
    return sorted(paths)


def material(kind):
    """Examples, not a writing manual. Keep the approved baseline and the
    scene-specific sample as actual prose; annotations stay with the arbiter."""
    refs = authorial.SKILL_DIR / "references"
    classic, filename = REFERENCES[kind]
    library = (refs / "horror-masters.md").read_text(encoding="utf-8")
    excerpt = re.search(rf"(?ms)^## {classic} — .*?(?=^## |\Z)", library)
    require(excerpt is not None, "reference missing")
    classical_prose = "\n".join(
        line.removeprefix("> ").removeprefix(">")
        for line in excerpt.group().splitlines() if line.startswith(">")
    ).strip()
    require(bool(classical_prose), "reference missing")

    approved = (refs / "player-references-1-3.md").read_text(encoding="utf-8")
    layout = re.search(r"(?ms)^Шики пошёл в резиденцию главы Кусы\..*?\Z", approved)
    emotion = re.search(r"(?ms)^Она даже улыбнулась\..*?(?=^Редакторский ориентир второго фрагмента:)", approved)
    require(layout is not None and emotion is not None, "reference missing")
    source = (refs / filename).read_text(encoding="utf-8")
    if kind in ("dialogue", "ensemble"):
        selected = source.split("\n---\n", 1)[1].strip()
    elif kind == "combat":
        selected = source[source.index("**13 сентября"):].strip()
    else:
        # The embodied reference is an annotated comparison; send the actual
        # quoted successful prose, not the surrounding editorial directives.
        selected = source.split("**Удачный фрагмент, .037 (дословно):**", 1)[1]
        selected = selected.split("Состояние здесь существует", 1)[0].strip()
    return {
        "reader_taste": (
            "Читателю интересны самостоятельные, противоречивые личности, "
            "психологическая глубина, живые отношения, мрачный и непостижимый мир, "
            "драматическая выразительность и осязаемость происходящего. "
            "Литературные ориентиры: Достоевский, Лавкрафт, Эдгар Аллан По, "
            "Толкин, Булгаков, Чехов, Толстой. Это палитра, не имитация."
        ),
        "shiki_character": (
            "Мугами Шики, 42 года, врач, шиноби, отшельник дракона, Первый Сэнкагэ, "
            "муж Карин, отец Юи и Рику. Собственный кодекс и рациональная допустимость "
            "жёстких средств соседствуют с избирательным состраданием, готовностью "
            "помочь вопреки порядку и высокой ценностью личной свободы. "
            "Близость, независимость, ответственность и собственные убеждения могут "
            "вступать в противоречие. Это персонаж, а не психологический портрет игрока."
        ),
        "approved_scene_baseline": layout.group().strip(),
        "emotional_example": emotion.group().strip(),
        "selected_classical_reference": classical_prose,
        "selected_player_reference": selected,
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
    cursor, local = packet["predecessor"], {previous["id"]: previous}
    if packet.get("revision"):
        from .hot import turn_number
        cursor = previous.get("review", {}).get("predecessor")
        require(isinstance(cursor, str) and TURN.fullmatch(cursor)
                and turn_number(cursor) < turn_number(previous["id"]), "revision predecessor")
        local = {}  # exclude the rejected prose, keep only the earlier episode
    episode = Episode(root, {"cursor": cursor}, local, complete=True,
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
                         if i not in episode.recent or packet.get("episode_facts")}
    if packet.get("episode_facts"):
        # Explicit arbiter continuity digest is a literary alternative, never
        # a change to the canonical archive or an automatic truncation.
        fields["episode_facts"] = public_text(packet["episode_facts"])
        fields.pop("episode")
        fields.pop("previous_scene")
        fields.pop("recent_scenes", None)
    if packet.get("voice_sources"):
        fields["character_examples"] = {
            public_text(name): {i: episode.scene(i) for i in dict.fromkeys(ids)}
            for name, ids in packet["voice_sources"].items()
        }
    # Old packets may still carry the retired manual; never forward it.
    fields.pop("literary_gm", None)
    visible = {k: packet[k] for k in ("player", "header", "place", "decision")}
    visible["visible"] = fields
    visible["literary_material"] = material(packet["reference"])
    if packet.get("revision"):
        visible["task"] = "Новая художественная версия уже разрешённой сцены с теми же событиями."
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


def split_author_text(text):
    """The optional author note is an untrusted candidate, never canonical gm."""
    text = re.sub(r"\A[ \t]*\[СЦЕНА\][ \t]*:?[ \t]*", "", text.strip()).lstrip()
    parts = re.split(r"(?m)^[ \t]*\[ФАКТЫ\][ \t]*:?[ \t]*(?=\r?$|\S)", text, maxsplit=1)
    return parts[0].rstrip(), parts[1].strip() if len(parts) == 2 else ""


def final_output(choice):
    """Normalize the chat footer, not the author's prose or the adjudication.

    A normal provider stop is required. A missing/variant display footer alone
    is not evidence that the scene was truncated. The arbiter still checks the
    complete text and the player's intent before accepting the canonical turn.
    """
    gm = choice["message"]["content"]
    require(choice.get("finish_reason") != "length", "truncated prose")
    require(choice.get("finish_reason") == "stop", "non-normal completion")
    require(isinstance(gm, str) and gm.strip(), "empty prose")
    gm, facts = split_author_text(gm)
    require(bool(gm), "empty prose")
    if not gm.endswith("**Ход Шики.**"):
        gm = re.sub(r"(?m)^[ \t]*\*{0,3}Ход Шики[.!]?\*{0,3}[ \t]*\Z",
                    "", gm).rstrip()
        require(bool(gm), "empty prose")
        gm += "\n\n**Ход Шики.**"
    require(authorial.published_scene(gm) is not None, "missing dated scene")
    return gm, facts


def final_prose(choice):
    """Compatibility: callers interested only in publishable prose."""
    return final_output(choice)[0]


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
    gm, facts = final_output(choice)
    usage = {k: v for k, v in (obj.get("usage") or {}).items() if k in
             ("prompt_tokens", "completion_tokens", "total_tokens",
              "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
             and type(v) is int and v >= 0}
    return {"schema": SCHEMA, "model": MODEL, "id": packet["id"],
            "predecessor": packet["predecessor"], "turn_sha": packet["turn_sha"],
            "request_blob": request_blob, "request_sha256": request_digest(packet),
            "gm": gm, "usage": usage, **({"facts": facts} if facts else {})}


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
    parser.add_argument("command", choices=["run", "publish-check", "checkout-paths"])
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    a = parser.parse_args()
    if a.command != "checkout-paths" and a.receipt is None:
        parser.error("--receipt is required")
    try:
        if a.command == "checkout-paths":
            print("\n".join(checkout_paths(a.state, _json(a.state / REQUEST))))
            return 0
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

"""Offline, source-bound reconstruction. Never replay or change a played turn."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

from . import history_access, hot, presence, agent_memory
from .agent_api import Models, ProviderUnavailable, require, dumps, sha_text
from .episode import ID

VERSION = "npr-reconstruction/1"
DIR = "memory/reconstruction"
STUDY = """Прочитай КАЖДУЮ запись истории интерактивного романа. Это исследование, не новый игровой ход.
Верни receipts: для каждого turn ровно одна дословная цитата из gm (или player, если внеигровая поправка/нет gm).
Верни claims: существенные события и изменения состояний, отношения и их развитие, обещания, знания и канал получения, вещи, места, способности, факты хронологии, прямые поправки игрока. Сохраняй также индивидуальный голос: точные реплики конкретных персонажей с контекстом, особенно важные для их отношений, характера и манеры речи. Не превращай всех в один тип личности.
Для каждого claim: turn, field (gm/player), точная непрерывная quote, subject (ID из actors, если известен, иначе точное имя), predicate (краткое устойчивое обозначение свойства/действия на русском), object (конкретное значение с контекстом), related (ID или имена действительно связанных сущностей), holder (носитель знания/мнения, иначе пустая строка), event_at (дата самого события только если прямо установлена, иначе пустая строка), modality. Отличай факт мира от сказанного персонажем, намерения, предположения, воспоминания и ошибки повествования. Не выводи факты из обычной заявки игрока: она намерение, не результат. Прямую поправку игрока отделяй от игровой реплики. Не приписывай знания всем присутствующим, если они не могли узнать. Указывай точные имена и адресата, не объединяй похожих персонажей. Не превращай раннее состояние в нынешнее. Лучше меньше достоверных содержательных утверждений, чем выдуманные связи. Дословная реплика modality=speech должна принадлежать subject. Не пиши литературные советы, не изменяй источники и не продолжай сюжет.
"""
AUDIT = """Независимо проверь каждое извлечение из архивной истории по source_records и действующим поправкам. Верни decisions ровно для всех индексов: keep=true только если источник действительно поддерживает субъект, содержание, носителя знания, модальность, дату и принадлежность реплики. Не считай заявление игрока состоявшимся действием; слова NPC не равны объективному факту. Не утверждай, что прошлое состояние всё ещё действует. Не сохраняй неверно приписанные реплики, противоречащие прямой поправке выводы или домыслы. При сомнении keep=false. Не переписывай произведение и не создавай новые факты. Причина краткая."""
MODES = {"event", "condition", "relationship", "knowledge", "reported", "intent",
         "belief", "speech", "correction", "uncertain"}
FIELDS = {"turn", "field", "quote", "subject", "predicate", "object", "related",
          "holder", "event_at", "modality"}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def records(state):
    """Newest accepted edition, excluding retractions before deduplication."""
    state = Path(state)
    turn = json.loads((state / "recovery/TURN.json").read_text(encoding="utf-8"))
    ceiling = hot.turn_number(turn["id"])
    retracted = history_access.retracted_versions(state)
    result = {}
    def add(row):
        ident = row.get("id")
        if not isinstance(ident, str) or not ID.fullmatch(ident) or hot.turn_number(ident) > ceiling:
            return
        if history_access.is_retracted(row, retracted):
            return
        item = {key: row.get(key) or "" for key in ("id", "at", "place", "kind", "player", "gm")}
        if isinstance(item["player"], str) and isinstance(item["gm"], str) and (item["gm"] or item["player"]):
            result[ident] = item
    for path in sorted((state / "archive").glob("session-*-turns.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                add(json.loads(line))
    add(turn)
    require(turn["id"] in result, "Current accepted record missing")
    return dict(sorted(result.items(), key=lambda pair: hot.turn_number(pair[0])))


def source_digest(row):
    return sha_text(dumps(row))


def batches(rows, max_bytes=85000, max_turns=24):
    out, chunk, size, session = [], [], 0, None
    for row in rows.values():
        number = hot.turn_number(row["id"])[0]
        length = len(dumps(row).encode("utf-8"))
        if chunk and (session != number or len(chunk) >= max_turns or size + length > max_bytes):
            out.append(chunk)
            chunk, size = [], 0
        chunk.append(row)
        size += length
        session = number
    if chunk:
        out.append(chunk)
    return out


def key_for(batch):
    return sha_text(dumps([VERSION, batch]))[:24]


def anchored(item, records):
    require(isinstance(item, dict) and item.get("turn") in records
            and item.get("field") in ("gm", "player"), "Missing archive source")
    row = records[item["turn"]]
    quote = item.get("quote")
    require(isinstance(quote, str) and quote.strip() and quote in row[item["field"]],
            "Archive evidence is not an exact quotation")
    return row


def validate_read(answer, batch):
    by_id = {row["id"]: row for row in batch}
    require(isinstance(answer, dict) and set(answer) == {"receipts", "claims"},
            "Invalid archive reading")
    require(isinstance(answer["receipts"], list) and isinstance(answer["claims"], list),
            "Invalid archive reading arrays")
    receipt_ids = []
    for row in answer["receipts"]:
        require(isinstance(row, dict) and set(row) == {"turn", "field", "quote"},
                "Invalid reading receipt")
        anchored(row, by_id)
        receipt_ids.append(row["turn"])
    require(len(receipt_ids) == len(by_id) and set(receipt_ids) == set(by_id),
            "Incomplete archive reading coverage")
    claims, invalid = [], 0
    for row in answer["claims"]:
        try:
            require(isinstance(row, dict) and set(row) == FIELDS, "Malformed archive claim")
            source = anchored(row, by_id)
            require(all(isinstance(row[k], str) for k in FIELDS - {"related"})
                    and isinstance(row["related"], list) and all(isinstance(s, str) for s in row["related"])
                    and row["subject"].strip() and row["predicate"].strip() and row["object"].strip()
                    and row["modality"] in MODES, "Malformed archive claim values")
            require(row["field"] == "gm" or row["modality"] in ("intent", "correction", "uncertain"),
                    "Player intent is not a played result")
            require(source["kind"] not in ("ooc", "technical", "void") or
                    row["modality"] in ("correction", "uncertain"), "Technical entry is not a world event")
            require(row["modality"] != "knowledge" or row["holder"].strip(), "Knowledge lacks a holder")
            claims.append(row)
        except (ValueError, KeyError, TypeError):
            invalid += 1
    return claims, invalid


def apply_audit(claims, verdict):
    require(isinstance(verdict, dict) and set(verdict) == {"decisions"}
            and isinstance(verdict["decisions"], list), "Invalid archive audit")
    seen, accepted = set(), []
    for decision in verdict["decisions"]:
        require(isinstance(decision, dict) and set(decision) == {"index", "keep", "reason"}
                and type(decision["index"]) is int and type(decision["keep"]) is bool
                and isinstance(decision["reason"], str), "Malformed archive audit decision")
        index = decision["index"]
        require(0 <= index < len(claims) and index not in seen, "Invalid archive audit index")
        seen.add(index)
        if decision["keep"]:
            accepted.append(claims[index])
    require(len(seen) == len(claims), "Incomplete independent archive audit")
    return accepted


def matching_actors(batch, names):
    text = " ".join(row["gm"] + " " + row["player"] for row in batch).casefold().replace("ё", "е")
    return {key: item["display"] for key, item in names.items()
            if key == "shiki" or any(len(form) >= 3 and form.replace("ё", "е") in text
                                    for form in item["forms"] + list(item["parts"]))}


def read_batch(batch, names, corrections, models=None, *, reading_path=None):
    """Free-only analysis; persist valid reading before separate audit calls."""
    models = models or Models(timeout=150)
    inputs = {"source_records": {r["id"]: r for r in batch}, "actors": matching_actors(batch, names)}
    ids = set(inputs["source_records"])
    inputs["player_corrections"] = [c["correction"] for c in corrections if ids.intersection(c["source_turns"])]
    hashes = {r["id"]: source_digest(r) for r in batch}
    reading = None
    if reading_path is not None and reading_path.is_file():
        saved = json.loads(reading_path.read_text(encoding="utf-8"))
        if saved.get("source_hashes") == hashes:
            reading = saved["reading"]
    if reading is None:
        reading = models.call("keeper", "archive_study", STUDY, inputs, deliberate=True)
        validate_read(reading, batch)
        if reading_path is not None:
            write_json(reading_path, {"source_hashes": hashes, "reading": reading})
    claims, invalid = validate_read(reading, batch)
    # Preserve the expensive reading even when the separate review fails.
    reviewed = []
    for start in range(0, len(claims), 12):
        chunk = claims[start:start + 12]
        audit_path = reading_path.with_name(reading_path.stem + f".audit-{start}.json") if reading_path else None
        digest = sha_text(dumps(chunk))
        verdict = None
        if audit_path is not None and audit_path.is_file():
            saved = json.loads(audit_path.read_text(encoding="utf-8"))
            if saved.get("claims_sha256") == digest:
                verdict = saved["verdict"]
        if verdict is None:
            refs = {row["turn"] for row in chunk}
            scoped = {**inputs, "source_records": {i: row for i, row in inputs["source_records"].items() if i in refs}}
            verdict = models.call("keeper", "archive_audit", AUDIT, {**scoped, "claims": chunk}, deliberate=True)
            apply_audit(chunk, verdict)
            if audit_path is not None:
                write_json(audit_path, {"claims_sha256": digest, "verdict": verdict})
        reviewed.extend(apply_audit(chunk, verdict))
    return {"schema": VERSION, "key": key_for(batch), "turns": list(inputs["source_records"]),
            "source_hashes": {r["id"]: source_digest(r) for r in batch},
            "receipts": reading["receipts"], "claims": reviewed,
            "discarded": invalid + len(claims) - len(reviewed), "writer": "nemotron-ultra-free",
            "auditor": "nemotron-ultra-free-separate-call"}


def entity_id(label, names):
    if label in names:
        return label
    return presence.resolve(label, names) if label else None


def render(state, rows, parts, names, basis, complete):
    """New graph and wiki. Projections are evidence pointers, never new canon."""
    dest = state / DIR
    dest.mkdir(parents=True, exist_ok=True)
    covered, claims, discarded = set(), [], 0
    for part in parts:
        covered.update(part["turns"])
        discarded += part["discarded"]
        for item in part["claims"]:
            row = rows[item["turn"]]
            subject = entity_id(item["subject"], names)
            related = sorted({key for label in item["related"] if (key := entity_id(label, names))})
            holder = entity_id(item["holder"], names)
            claims.append({**item, "subject_id": subject, "related_ids": related, "holder_id": holder,
                           "recorded_at": row["at"], "source_sha256": source_digest(row)})
    claims.sort(key=lambda c: (hot.turn_number(c["turn"]), c["subject"], c["predicate"], c["object"]))
    manifest = {"schema": VERSION, "basis": basis, "cursor": next(reversed(rows)),
                "complete": bool(complete and covered == set(rows)), "turns": len(rows),
                "reviewed_turns": len(covered), "claims": len(claims),
                "discarded": discarded, "batches": len(parts)}
    # Full deterministic chronology includes even sources with no extracted claims.
    with (dest / "turns.jsonl").open("w", encoding="utf-8") as stream:
        previous = None
        for ident, row in rows.items():
            stream.write(dumps({"id": ident, "at": row["at"], "place": row["place"],
                          "kind": row["kind"], "previous": previous, "sha256": source_digest(row)}) + "\n")
            previous = ident
    with (dest / "claims.jsonl").open("w", encoding="utf-8") as stream:
        for row in claims:
            stream.write(dumps(row) + "\n")
    actors = defaultdict(list)
    dbpath = dest / "graph.sqlite"
    tmp = dest / "graph.tmp"
    tmp.unlink(missing_ok=True)
    with sqlite3.connect(tmp) as db:
        db.executescript("""
        CREATE TABLE turns(id TEXT PRIMARY KEY, at TEXT, place TEXT, previous TEXT, sha256 TEXT);
        CREATE TABLE claims(id INTEGER PRIMARY KEY, turn TEXT, mode TEXT, subject TEXT, payload TEXT);
        CREATE TABLE links(actor TEXT, claim INTEGER, role TEXT, PRIMARY KEY(actor,claim,role));
        CREATE INDEX links_actor ON links(actor);
        CREATE INDEX claims_turn ON claims(turn);
        CREATE VIRTUAL TABLE search USING fts5(text, tokenize='unicode61');
        """)
        previous = None
        for ident, row in rows.items():
            db.execute("INSERT INTO turns VALUES(?,?,?,?,?)",
                       (ident, row["at"], row["place"], previous, source_digest(row)))
            previous = ident
        for index, row in enumerate(claims, 1):
            db.execute("INSERT INTO claims VALUES(?,?,?,?,?)",
                       (index, row["turn"], row["modality"], row["subject_id"], dumps(row)))
            db.execute("INSERT INTO search(rowid,text) VALUES(?,?)",
                       (index, " ".join([row["subject"], row["predicate"], row["object"],
                                        row["holder"], row["quote"]])))
            for actor, role in [(row["subject_id"], "subject"), (row["holder_id"], "holder")] + [
                    (a, "related") for a in row["related_ids"]]:
                if actor:
                    db.execute("INSERT OR IGNORE INTO links VALUES(?,?,?)", (actor, index, role))
                    actors[actor].append((role, row))
    tmp.replace(dbpath)
    pages = dest / "wiki"
    pages.mkdir(exist_ok=True)
    index_lines = ["# Источниковая реконструкция истории", "",
        f"Покрытие: {manifest['reviewed_turns']} / {manifest['turns']} записей. "
        f"Проверенных извлечений: {manifest['claims']}.",
        "", "Сведения датированы и не означают автоматически текущее состояние. "
        "Слова, мнения и знания отделены от событий. Первичный текст и поздние поправки имеют приоритет.", ""]
    for actor, items in sorted(actors.items()):
        title = names[actor]["display"] or actor
        index_lines.append(f"- [{title}](wiki/{actor}.md) — {len(items)} связей")
        lines = [f"# {title}", "", "Датированная история и отношения (не новая биография).", ""]
        unique = {}
        for role, row in items:
            unique.setdefault(dumps(row), row)
        ordered = list(unique.values())
        for row in ordered:
            if row["modality"] == "speech":
                continue
            lines.append(f"- {row['recorded_at']} · {row['turn']} · {row['modality']}: "
                         f"{row['subject']} — {row['predicate']} — {row['object']}.")
        lines.extend(["", "## Индивидуальный голос", ""])
        for row in ordered:
            if row["modality"] == "speech" and row["subject_id"] == actor:
                lines.append(f"- {row['turn']}: «{row['quote']}»")
        (pages / (actor + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (dest / "INDEX.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    write_json(dest / "manifest.json", manifest)
    return manifest


def context(memory, actors, query, *, limit=12):
    """Fetch a small, source-verified graph slice plus individual speech samples."""
    dest = memory.state / DIR
    try:
        meta = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
        if not meta.get("complete") or meta.get("schema") != VERSION:
            return {}
        if hot.turn_number(meta["cursor"]) > hot.turn_number(memory.ctx.nxt["cursor"]):
            return {}
        terms = list(dict.fromkeys(re.findall(r"[а-яёa-z0-9]{4,}", query.casefold())))[:15]
        rows = {}
        with sqlite3.connect("file:" + str(dest / "graph.sqlite") + "?mode=ro", uri=True) as db:
            if terms:
                search = " OR ".join('"' + word + '"*' for word in terms)
                for ident, payload in db.execute(
                    "SELECT c.id,c.payload FROM search JOIN claims c ON c.id=search.rowid "
                    "WHERE search MATCH ? ORDER BY rank LIMIT ?", (search, limit)):
                    rows[ident] = json.loads(payload)
            for actor in actors:
                for ident, payload in db.execute(
                    "SELECT DISTINCT c.id,c.payload FROM links l JOIN claims c ON c.id=l.claim "
                    "WHERE l.actor=? AND c.mode!='speech' ORDER BY c.id DESC LIMIT 4", (actor,)):
                    rows[ident] = json.loads(payload)
                for direction in ("ASC", "DESC"):
                    for ident, payload in db.execute(
                        "SELECT c.id,c.payload FROM claims c WHERE c.subject=? AND c.mode='speech' "
                        "ORDER BY c.id " + direction + " LIMIT 2", (actor,)):
                        rows[ident] = json.loads(payload)
        confirmed = []
        for row in rows.values():
            actual = memory.scene(row["turn"])
            if actual and row["quote"] in (actual.get(row["field"]) or ""):
                confirmed.append(row)
        return {"through": meta["cursor"], "evidence": confirmed,
                "rule": "Исторические свидетельства, не актуальный факт автоматически; поздняя поправка выше."}
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return {}


def run(state, basis, workers=1, checkpoint=None, *, max_batches=4, max_calls=20):
    state = Path(state)
    dest = state / DIR
    partdir = dest / "batches"
    partdir.mkdir(parents=True, exist_ok=True)
    rows = records(state)
    world = json.loads((state / "recovery/HOT.json").read_text(encoding="utf-8"))
    names = presence.roster(state, world)
    names["shiki"] = presence._entry(["Мугами Шики", "Шики", "Сэнкагэ"])
    corrections = agent_memory.rulings()
    planned = batches(rows)
    done, pending = {}, []
    for batch in planned:
        key = key_for(batch)
        path = partdir / (key + ".json")
        if path.is_file():
            part = json.loads(path.read_text(encoding="utf-8"))
            if (part.get("schema") == VERSION and part.get("source_hashes") ==
                    {r["id"]: source_digest(r) for r in batch}):
                done[key] = part
                continue
        pending.append(batch)
    print(dumps({"phase": "planned", "turns": len(rows), "batches": len(planned),
                 "pending": len(pending)}), flush=True)
    # Manual bounded run. No paid calls, no parallel burst against the free quota.
    models = Models(timeout=150, call_limits={"keeper": max_calls})
    failed = []
    processed = 0
    for batch in pending:
        if processed >= max_batches or models.calls["keeper"] >= max_calls:
            break
        key = key_for(batch)
        processed += 1
        try:
            part = read_batch(batch, names, corrections, models,
                              reading_path=dest / "readings" / (key + ".json"))
            write_json(partdir / (key + ".json"), part)
            done[key] = part
        except (ProviderUnavailable, ValueError, KeyError, TypeError) as error:
            failed.append(key)
            reason = error.reason if isinstance(error, ProviderUnavailable) else type(error).__name__
            print(dumps({"phase": "batch_failed", "key": key, "reason": reason}), flush=True)
            # Do not burn through an exhausted daily quota or unavailable provider.
            if isinstance(error, ProviderUnavailable):
                break
        finally:
            write_json(dest / "progress.json", {"basis": basis, "cursor": next(reversed(rows)),
                       "reviewed_batches": len(done), "total_batches": len(planned),
                       "failed": failed, "free_calls_this_run": models.calls["keeper"]})
            if checkpoint:
                checkpoint()
    result = render(state, rows, list(done.values()), names, basis, len(done) == len(planned))
    result["free_calls_this_run"] = models.calls["keeper"]
    print(dumps(result), flush=True)
    if checkpoint:
        checkpoint()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--basis", required=True)
    parser.add_argument("--branch")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--max-batches", type=int, default=4)
    parser.add_argument("--max-calls", type=int, default=20)
    args = parser.parse_args()
    require(re.fullmatch(r"[a-f0-9]{40}", args.basis) is not None, "Invalid pinned state")
    require(1 <= args.workers <= 6, "Invalid worker count")
    def git(*parts):
        return subprocess.check_output(["git", "-C", str(args.state), *parts],
                                       stderr=subprocess.STDOUT).decode().strip()
    def checkpoint():
        git("add", "--", DIR)
        if git("status", "--porcelain", "--", DIR):
            git("commit", "-m", "Checkpoint source-grounded memory reconstruction")
            git("push", "origin", "HEAD:refs/heads/" + args.branch)
    if args.branch:
        require(re.fullmatch(r"memory/shiki-rebuild-[0-9]+", args.branch) is not None,
                "Invalid reconstruction branch")
        require(git("merge-base", args.basis, "HEAD") == args.basis, "Wrong reconstruction snapshot")
    else:
        require(git("rev-parse", "HEAD") == args.basis, "Wrong reconstruction snapshot")
    require(1 <= args.max_batches <= 12 and 1 <= args.max_calls <= 30, "Invalid free run budget")
    run(args.state, args.basis, args.workers, checkpoint if args.branch else None,
        max_batches=args.max_batches, max_calls=args.max_calls)


if __name__ == "__main__":
    main()

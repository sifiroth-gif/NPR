"""Source-bound corrections of an already authored scene, not literary editing."""
from __future__ import annotations

import re
from .agent_api import require
from .episode import ID
from . import hot, history_access

PAST = re.compile(r"вчера|позавчера|прежде|раньше|недавн|давн[оы]|назад|"
                  r"прошл[а-яё]*|второй день|третий день|нескольк[а-яё]* (?:лет|дней)|"
                  r"письм[а-яё]*|обеща[а-яё]*|прочита[а-яё]*|помнил|помнила|вспомнил|"
                  r"с тех пор|тогда ещё|много лет|слышал[аи]?|услышал[аи]?|присутствовал|"
                  r"пополудни|утренн[а-яё]* спор|как держался|когда говорил|приходил[аи]?|"
                  r"на гонке|у реки|сообщени[а-яё]*|вчерашн[а-яё]*|сказанн[а-яё]*", re.I)


def historical_spans(gm):
    """Navigation for obligatory review; a regex match is not itself a claim."""
    parts = re.split(r"(?<=[.!?…])\s+|\n+", gm)
    return [{"index": n, "text": part.strip()} for n, part in enumerate(parts)
            if PAST.search(part) and part.strip() and not part.strip().startswith("**")]


def plain(value):
    """Readable source excerpts with original strings intact for quote checks."""
    if isinstance(value, dict):
        return "\n".join(f"{key}: {plain(item)}" for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return "\n".join(plain(item) for item in value)
    return "" if value is None else str(value)


def sources(flow, writer_input, memory, gm):
    """Read-only sources at the same predecessor, including the previous room."""
    packet = writer_input["scene_context"]
    literary = writer_input.get("literary_memory") or {}
    before = flow.ctx.world.get("scene") or {}
    actors = list(dict.fromkeys([*writer_input.get("present", []),
                                *before.get("present", [])]))
    catalog = {
        "player": plain({"declaration": writer_input["player"], "units": writer_input["units"],
                         "dialogue": packet.get("dialogue"),
                         "interruption": writer_input.get("interruption_card")}),
        "arbitration": plain({k: v for k, v in packet.items() if k not in ("episode", "history")})
                       + "\n" + writer_input.get("arbiter_context", ""),
        "current_state": plain({"before": flow.ctx.nxt["lag"]["at"],
                                "place_before": flow.ctx.world["cursor"].get("place"),
                                "positions_before": before.get("positions"),
                                "body_before": flow.ctx.episode.body,
                                "inventory": literary.get("inventory"),
                                "confirmed_inventory_changes": writer_input.get("confirmed_inventory_changes")}),
        "hero_canon": plain(literary.get("shiki_portrait")),
        "family": plain(literary.get("family")),
        "corrections": plain(literary.get("relevant_player_corrections")),
    }
    for actor in actors:
        if actor in ("shiki", "player"):
            continue
        card = (literary.get("people") or {}).get(actor) or memory.card(actor, writer_input["player"])
        if card:
            catalog["card:" + actor] = plain({k: v for k, v in card.items()
                    if k not in ("author_only_character", "relationship_to_shiki")})
    episode = flow.ctx.episode
    recent = sorted(episode.records, key=hot.turn_number, reverse=True)[:6]
    primary = set(packet.get("episode", {})) | set(packet.get("history", {})) | set(recent)
    # Do not dump the entire episode (the failed s48.026 review consumed 57k tokens).
    # Explicit citations, recent accepted records and relevant retrieval suffice.
    primary.update(i for i in flow.sources if i not in episode.recent and i in packet.get("history", {}))
    graph = literary.get("historical_graph") or {}
    primary.update(row["turn"] for row in graph.get("evidence", []) if row.get("turn"))
    shared = literary.get("historical_context") or {}
    primary.update(shared.get("sources", {}))
    for entries in literary.get("individual_voice", {}).values():
        primary.update(row["turn"] for row in entries)
    primary.update(ID.findall(catalog["corrections"]))
    primary.update(ID.findall(writer_input.get("arbiter_context", "")))
    primary.update(ID.findall(gm))
    fragments = [row["text"] for row in historical_spans(gm)]
    if fragments:
        try:
            recalled = memory.lookup({"query": " ".join(fragments)[:1200],
                                      "turns": [], "actors": actors[:6]})
            primary.update(recalled.get("sources", {}))
            if recalled.get("relevant_player_corrections"):
                catalog["corrections"] += "\n" + plain(recalled["relevant_player_corrections"])
        except (OSError, ValueError, KeyError, TypeError):
            # A missing lookup is not evidence that the author invented a fact.
            pass
    from .archive_rebuild import context as graph_context
    graph = graph_context(memory, actors, " ".join(fragments)[:1200] + " " + writer_input["player"], limit=8)
    primary.update(row["turn"] for row in graph.get("evidence", []) if row.get("turn"))
    for ident in sorted(primary, key=hot.turn_number):
        row = episode.record(ident) or {}
        if history_access.is_retracted(row, episode.versions):
            continue
        if row.get("kind") in ("ooc", "technical", "void"):
            if row.get("player"):
                catalog[ident] = plain({"at": row.get("at"), "correction": row["player"]})
            continue
        record = memory.scene(ident)
        if record:
            catalog[ident] = plain({"at": record.get("at"), "player": record.get("player"),
                                    "played": record["gm"]})
    return {key: value for key, value in catalog.items() if value.strip()}


def apply(gm, verdict, catalog, spans=None):
    """Apply non-overlapping exact replacements against the original text only."""
    expected_keys = {"edits", "refresh_projection", "unresolved"} | ({"history_checks"} if spans is not None else set())
    require(isinstance(verdict, dict) and set(verdict) == expected_keys, "Invalid scene review")
    require(type(verdict["refresh_projection"]) is bool, "Invalid projection review")
    require(isinstance(verdict["edits"], list) and isinstance(verdict["unresolved"], list),
            "Invalid review findings")
    ranges = []
    for finding, is_edit in [(row, True) for row in verdict["edits"]] + [
            (row, False) for row in verdict["unresolved"]]:
        expected = {"old", "source", "evidence", "reason"} | ({"new"} if is_edit else set())
        require(isinstance(finding, dict) and set(finding) == expected
                and all(isinstance(value, str) for value in finding.values()),
                "Malformed review finding")
        old, source, evidence = finding["old"], finding["source"], finding["evidence"]
        require(old.strip() and old != gm and gm.count(old) == 1
                and evidence.strip() and source in catalog and evidence in catalog[source]
                and finding["reason"].strip(), "Unanchored scene correction")
        if is_edit:
            new = finding["new"]
            require(old != new and "**Ход Шики.**" not in old and "**Ход Шики.**" not in new,
                    "Invalid local replacement")
            start = gm.index(old)
            ranges.append((start, start + len(old), new))
    if spans is not None:
        targets = {row["index"]: row["text"] for row in spans}
        checked = set()
        require(isinstance(verdict["history_checks"], list), "Missing historical review")
        for row in verdict["history_checks"]:
            require(isinstance(row, dict) and set(row) == {"index", "status", "source", "evidence", "reason"}
                    and type(row["index"]) is int and row["index"] in targets and row["index"] not in checked
                    and row["status"] in ("grounded", "not_historical", "needs_edit")
                    and all(isinstance(row[k], str) for k in ("source", "evidence", "reason"))
                    and row["reason"].strip(), "Invalid historical review")
            checked.add(row["index"])
            if row["status"] != "not_historical":
                require(row["source"] in catalog and row["evidence"].strip()
                        and row["evidence"] in catalog[row["source"]], "Unanchored historical claim")
            if row["status"] == "needs_edit":
                require(any(f["old"] in targets[row["index"]] or targets[row["index"]] in f["old"]
                            for f in verdict["edits"] + verdict["unresolved"]), "Historical error not repaired")
        require(checked == set(targets), "Incomplete historical review")
    require(not verdict["unresolved"], "Unresolved source contradiction")
    ranges.sort()
    require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), "Overlapping scene corrections")
    edited = gm
    for start, end, new in reversed(ranges):
        edited = edited[:start] + new + edited[end:]
    require(edited.strip() and edited.endswith("**Ход Шики.**") == gm.endswith("**Ход Шики.**"),
            "Review damaged the scene boundary")
    return edited, bool(ranges or verdict["refresh_projection"])



def review_index(data):
    """Offer exact source and scene addresses instead of asking the model to copy prose."""
    evidence, annotated, fragments = {}, {}, {}
    for key, raw in data["source_catalog"].items():
        lines = []
        # Every nonempty line is retained verbatim; labels are never evidence.
        for match in re.finditer(r"[^\n]+", raw):
            value = match.group().strip()
            if value:
                ident = "E" + str(len(evidence) + 1)
                evidence[ident] = (key, value)
                lines.append(f"[{ident}] {value}")
        annotated[key] = "\n".join(lines)
    for part in re.split(r"(?<=[.!?…])\s+|\n+", data["scene"]):
        value = part.strip()
        if value and not value.startswith("**") and data["scene"].count(value) == 1:
            fragments["S" + str(len(fragments) + 1)] = value
    return {**data, "source_catalog": annotated, "scene_fragments": fragments}, evidence, fragments


def resolve_review(verdict, evidence, fragments):
    """Resolve labels to exact original bytes; unknown labels still fail apply()."""
    import copy
    value = copy.deepcopy(verdict)
    if not isinstance(value, dict):
        return value
    for field in ("edits", "unresolved", "history_checks"):
        rows = value.get(field)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            ident = row.get("evidence")
            if isinstance(ident, str) and ident in evidence:
                # The unique address supplies both source and quote, without
                # trusting redundant free-text metadata from the provider.
                row["source"], row["evidence"] = evidence[ident]
            old = row.get("old")
            if isinstance(old, str) and old in fragments:
                row["old"] = fragments[old]
    return value


def checked_review(models, prompt, data, report=None):
    """Retry a rejected reviewer answer once, not the writer or arbitration."""
    from .agent_api import ProviderUnavailable

    errors = {
        "Invalid scene review", "Invalid projection review", "Invalid review findings",
        "Malformed review finding", "Unanchored scene correction", "Invalid local replacement",
        "Missing historical review", "Invalid historical review", "Unanchored historical claim",
        "Historical error not repaired", "Incomplete historical review",
        "Unresolved source contradiction", "Overlapping scene corrections",
        "Review damaged the scene boundary",
    }
    indexed, evidence, fragments = review_index(data)
    prompt += ("\nФормат ссылок в этом запросе: в evidence указывай только адрес E с цифрами "
               "из квадратных скобок source_catalog, а не перепечатанную цитату. "
               "Один адрес однозначно задаёт и источник, и его дословный текст. "
               "Для old используй короткий точный фрагмент scene или адрес S с цифрами "
               "из scene_fragments, если требуется замена целого предложения. "
               "new всегда содержит только новый текст, не адрес. "
               "Не придумывай адресов. Для not_historical оставь source и evidence пустыми. "
               "Для needs_edit без положительного исторического свидетельства укажи действительное "
               "основание ограничения (например, arbitration или corrections), а не выдуманную цитату.")
    repair = None
    for attempt in range(2):
        verdict = None
        try:
            verdict = models.call("keeper", "scene_review", prompt,
                                  indexed if repair is None else {**indexed, "review_repair": repair})
            resolved = resolve_review(verdict, evidence, fragments)
            reviewed, refresh = apply(data["scene"], resolved, data["source_catalog"],
                                      data["historical_spans"])
            return reviewed, refresh, resolved
        except (ValueError, ProviderUnavailable) as error:
            if isinstance(error, ProviderUnavailable):
                reason = "Invalid provider envelope" if error.reason == "invalid provider envelope" else "Provider unavailable"
                retryable = reason == "Invalid provider envelope"
            else:
                reason = str(error) if str(error) in errors else "Invalid review response"
                retryable = True
            if report:
                report({"stage": "scene_review_rejected", "attempt": attempt + 1,
                        "reason": reason})
            if attempt or not retryable:
                raise
            repair = {"reason": reason, "previous_verdict": verdict,
                      "instruction": "Исправь только указанный дефект проверки. Верни полный результат, "
                                     "проверь точность цитат и индексов. Не меняй исходную сцену, "
                                     "не скрывай доказанное существенное противоречие."}

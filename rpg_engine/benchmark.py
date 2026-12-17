"""Read-only comparison of retrieval and measured execution latency."""
import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import statistics
import tempfile
from time import perf_counter
from types import SimpleNamespace

from . import dream_keeper, historical_regression, hot
from .episode import Episode
from .writer_memory import WriterMemory


def latency(values):
    rows = sorted(values)
    return {"n": len(rows), "median_ms": round(statistics.median(rows), 3) if rows else None,
            "p95_ms": round(rows[math.ceil(.95 * len(rows)) - 1], 3) if rows else None}


@contextmanager
def search_mode(folder, *, associative=False):
    key = "NPR_WRITER_INDEX_DIR"
    previous = os.environ.get(key)
    previous_associative = os.environ.get("NPR_ASSOCIATIVE_MEMORY")
    os.environ["NPR_ASSOCIATIVE_MEMORY"] = "1" if associative else "0"
    try:
        if folder is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = str(folder)
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous
        if previous_associative is None:
            os.environ.pop("NPR_ASSOCIATIVE_MEMORY", None)
        else:
            os.environ["NPR_ASSOCIATIVE_MEMORY"] = previous_associative


def retrieval(state, cases, *, repeats=2):
    state = Path(state)
    before = historical_regression.hashes(state)
    current = json.loads((state / "recovery/TURN.json").read_text(encoding="utf-8"))
    records = dream_keeper.primary(state)
    cursor = current["id"]
    nxt = {"cursor": cursor}
    results = []
    def query(case):
        memory = WriterMemory(SimpleNamespace(state=state, nxt=nxt,
                              episode=Episode(state, nxt, {cursor: current})), {})
        started = perf_counter()
        response = memory.lookup({"query": case["query"], "turns": [], "actors": []})
        elapsed = (perf_counter() - started) * 1000
        sources = response["sources"]
        return list(sources), {i: dream_keeper.source_hash(v) for i, v in sources.items()}, elapsed
    with tempfile.TemporaryDirectory(prefix="npr-benchmark-") as directory:
        for mode, folder in (("scan", None), ("fts", directory), ("associative_scan", None), ("associative_fts", directory)):
            samples, times, cold = [], [], None
            with search_mode(folder, associative=mode.startswith("associative")):
                for run in range(repeats):
                    for case in cases:
                        expected = case["expected"]
                        if not all(ident in records and hot.turn_number(ident) <= hot.turn_number(cursor)
                                   and dream_keeper.source_hash(records[ident]) for ident in expected):
                            raise ValueError("Benchmark source not present: " + case["id"])
                        ids, hashes, ms = query(case)
                        if run == 0:
                            samples.append({"id": case["id"], "expected": expected, "retrieved": ids,
                                            "hashes": hashes, "hit_at_1": bool(ids and ids[0] in expected),
                                            "hit_at_3": bool(set(ids[:3]) & set(expected))})
                        if run == 0 and cold is None:
                            cold = round(ms, 3)
                        else:
                            times.append(ms)
            results.append({"mode": mode, "cold_first_ms": cold, "warm": latency(times),
                            "hits_at_1": sum(row["hit_at_1"] for row in samples),
                            "hits_at_3": sum(row["hit_at_3"] for row in samples), "cases": samples})
    historical_regression.check_hashes(state, before)
    parity = all(a["retrieved"] == b["retrieved"] and a["hashes"] == b["hashes"]
                 for a, b in zip(results[0]["cases"], results[1]["cases"]))
    return {"schema": "npr-retrieval-benchmark/1", "cursor": cursor, "case_count": len(cases),
            "repeats": repeats, "exact_parity": parity, "results": results,
            "limitations": ["Local lookup timings only; no GitHub queue or real model inference.",
                            "Source hit does not establish interpretation, knowledge or literary quality."]}


def execution(events):
    by_nonce = {}
    for event in events:
        nonce = event.get("nonce")
        if not isinstance(nonce, str):
            continue
        row = by_nonce.setdefault(nonce, {"terminal": None, "calls": [], "totals": []})
        if event.get("stage") == "provider_call":
            row["calls"].append(event)
        elif event.get("stage") == "execution_total":
            row["terminal"] = event.get("status")
            row["totals"].append(float(event["seconds"]) * 1000)
    calls = [call for row in by_nonce.values() for call in row["calls"]]
    keys = ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
    return {"schema": "npr-execution-benchmark/1", "commands": len(by_nonce),
            "saved": sum(row["terminal"] == "saved" for row in by_nonce.values()),
            "incomplete": sum(row["terminal"] is None for row in by_nonce.values()),
            "worker_latency": latency([ms for row in by_nonce.values() for ms in row["totals"]]),
            "provider_calls": len(calls), "failed_calls": sum(c.get("status") != "ok" for c in calls),
            "usage": {k: {"known_total": sum(c[k] for c in calls if type(c.get(k)) is int),
                          "unknown_calls": sum(type(c.get(k)) is not int for c in calls)} for k in keys},
            "cost_usd": None, "note": "Unknown cost is not zero; no inferred prices. Worker latency excludes queue/checkout."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("retrieval")
    search.add_argument("state", type=Path)
    search.add_argument("cases", type=Path)
    search.add_argument("--repeats", type=int, default=2)
    search.add_argument("--output", type=Path)
    metrics = sub.add_parser("execution")
    metrics.add_argument("logs", type=Path)
    args = parser.parse_args()
    if args.command == "retrieval":
        if args.repeats < 1:
            parser.error("repeats must be positive")
        result = retrieval(args.state, json.loads(args.cases.read_text(encoding="utf-8"))["cases"], repeats=args.repeats)
        if args.output:
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in result.items() if k != "results"} |
                         {"modes": [{k: v for k, v in row.items() if k != "cases"} for row in result["results"]]},
                         ensure_ascii=False))
        return 0 if result["exact_parity"] else 1
    events = []
    for line in args.logs.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line[line.index("{"):])
            if isinstance(event, dict):
                events.append(event)
        except ValueError:
            continue
    print(json.dumps(execution(events), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""One read-only author perspective from shared experience, not a game gate."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from . import author_experience as experience
from . import author_direction as direction
from . import author_attention as attention
from . import author_affect as affect
from . import meaning

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "npr-author-perspective/1"
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError)
NOTICE = ("Авторская перспектива, не канон, не знание NPC, не обязательный план, "
          "не заявка игрока и не предписание тона. Отношения, намерения и "
          "ассоциации могут измениться. Недоступность не означает утрату опыта.")


def load(root=ROOT):
    """One read of each source in a stable local checkout.

    A bad optional file is reported separately. No writes or generated
    persistent cache. For cross-session Git reads use one commit revision.
    """
    folder = Path(root) / "campaigns/shiki/author"
    state = {"memory": None, "direction": None, "affect": None, "unavailable": []}
    try:
        state["memory"] = experience.load(folder / "EXPERIENCE.json")
    except ERRORS:
        state["unavailable"] = ["experience", "direction", "affect"]
        return state
    for name, module in (("direction", direction), ("affect", affect)):
        try:
            state[name] = module.load(folder / (name.upper() + ".json"),
                                      memory=state["memory"])
        except ERRORS:
            state["unavailable"].append(name)
    return state


def project(state, *, cursor, query="", anchors=(), enc=None):
    """Use one snapshot; common notes emitted once, views reference their IDs.

    All three views are current writing contents. Explicit game source
    bounds are checked, not a full historical replay of author state.
    """
    result = {"schema": SCHEMA, "notice": NOTICE, "cursor": cursor,
              "unavailable": list(state["unavailable"]), "direction": [],
              "focus": [], "peripheral": [], "affect": {
                  "background": [], "relationship": [], "carryover": []},
              "notes": {}, "semantic": "not_requested"}
    memory = state["memory"]
    if memory is None:
        return result
    aims = state["direction"]
    if aims is None:
        aims = {"schema": direction.SCHEMA, "entries": []}
    eligible = direction.at_cursor(aims, memory, cursor)
    result["direction"] = direction.current(eligible, memory, scope="writing")
    assoc = attention.search(memory, eligible, query, cursor=cursor,
                             anchors=anchors, enc=enc)
    result["semantic"] = assoc["semantic"]
    notes = {n["id"]: n for n in memory["notes"]}

    def include(ident):
        if ident not in result["notes"]:
            n = notes[ident]
            result["notes"][ident] = {
                "title": n["title"], "observation": n["observation"],
                "sources": n["sources"], "revision": len(n["revisions"]),
                "current": n["revisions"][-1],
            }

    for key in ("focus", "peripheral"):
        for row in assoc[key]:
            include(row["id"])
            result[key].append({"id": row["id"], "reasons": row["reasons"]})
    if state["affect"] is not None:
        perspective = affect.project(state["affect"], memory, cursor=cursor,
                                     cues=[r["id"] for r in result["focus"]])
        for kind, rows in perspective.items():
            for row in rows:
                include(row["id"])
                result["affect"][kind].append({
                    "id": row["id"], "matched_cues": row["matched_cues"]})
    # Direction links pin their own historical bases; do not silently replace
    # these with the latest meaning or inject the full history into the scene.
    return copy.deepcopy(result)


def for_scene(root=ROOT, *, cursor, scene, player="", people=None):
    """Author-only context; an absent optional record never blocks a turn."""
    try:
        state = load(root)
        query, anchors = attention.scene_query(scene, player, people or {})
        return project(state, cursor=cursor, query=query, anchors=anchors)
    except ERRORS:
        return {"schema": SCHEMA, "notice": NOTICE, "cursor": cursor,
                "unavailable": ["projection"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cursor", required=True, help="accepted game cursor")
    parser.add_argument("--query", default="")
    parser.add_argument("--anchor", action="append", default=[])
    parser.add_argument("--semantic", action="store_true")
    args = parser.parse_args()
    state = load(args.root)
    enc = meaning.encoder() if args.semantic else None
    result = project(state, cursor=args.cursor, query=args.query,
                     anchors=args.anchor, enc=enc)
    if args.semantic and enc is None:
        result["semantic"] = "unavailable"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

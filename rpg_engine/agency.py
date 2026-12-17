"""Validate the technical registration of player declarations and exact prose binding."""
from .agent_api import require, sha_text
from .player_gate import units

PROTOCOL = "npr-agents/1"
DISPOSITIONS = {"spoken", "done", "attempt", "interrupted", "deferred", "delegated", "context"}


def validate(turn):
    review = turn.get("review") or {}
    record = review.get("agency")
    require(isinstance(record, dict) and set(record) == {"units", "player_sha", "scene_sha"},
            "Missing player-agency review")
    require(record["player_sha"] == sha_text(turn["player"])
            and record["scene_sha"] == sha_text(turn["gm"]), "Review belongs to other text")
    dispositions = record["units"]
    require(isinstance(dispositions, list) and len(dispositions) == len(units(turn["player"]))
            and all(isinstance(row, str) and row in DISPOSITIONS for row in dispositions),
            "Review did not account for each player declaration")
    interruption = review.get("interruption")
    if interruption is not None:
        require(isinstance(interruption, dict) and interruption.get("at") == turn["at"]
                and interruption.get("priority") == "interrupt_player"
                and isinstance(interruption.get("units"), list)
                and [row.get("outcome") for row in interruption["units"]] == dispositions,
                "Invalid interruption receipt")

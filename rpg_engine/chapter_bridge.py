"""Adapt the original deterministic pinned-chapter engine to the live service."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .agent_api import require

PROGRAM = r"""
const fs = require("node:fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const {plan, packet, turn, decision, probe} = JSON.parse(fs.readFileSync(0, "utf8"));
try {
  const engine = Function("return (" + code + ")")()();
  const locked = engine.lock(engine.open(packet.narrative, plan), packet, turn, decision, probe);
  process.stdout.write(JSON.stringify({
    receipt: JSON.parse(locked.seed).receipt,
    observations: locked.writer.observations,
    events: locked.events,
  }));
} catch (error) {
  process.stdout.write(JSON.stringify({error: error.message}));
}
"""


def clean_proposal(plan, packet, decision):
    """Discard impossible chapter IDs from a model proposal, never a legal new intervention.

    Prior marks and event IDs are not new interventions. A known, new signal still goes
    through all original timing, causal, roll and access checks in narrative.js.
    """
    if not plan:
        return decision
    signals = json.loads(plan["content"])["signals"]
    previous = (packet["narrative"].get("progress") or {}).get("marks") or {}
    items = decision["interventions"]
    return {**decision, "interventions": [
        row for row in items if isinstance(row, dict) and row.get("id") in signals
        and row["id"] not in previous]}


def lock(plan, packet, turn, decision, *, probe=False):
    if not plan:
        require(not decision["interventions"] and not decision["disclosures"],
                "Chapter interventions without a pinned chapter")
        return {"receipt": None, "observations": [], "events": []}
    js = Path(__file__).with_name("narrative.js")
    data = {"plan": plan, "packet": packet, "turn": turn, "decision": decision, "probe": probe}
    output = subprocess.run(["node", "-e", PROGRAM, str(js)],
                            input=json.dumps(data, ensure_ascii=False).encode(),
                            capture_output=True, check=True, timeout=8)
    result = json.loads(output.stdout)
    require("error" not in result, result.get("error", "Chapter rejected"))
    return result

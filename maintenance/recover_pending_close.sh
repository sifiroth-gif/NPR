#!/usr/bin/env bash
# Recover a pending Shiki session close without GitHub Actions.
# Run with bash from an authenticated NPR checkout (Python 3.12 recommended).
# All generated state stays in an isolated worktree until every check succeeds.
set -euo pipefail
export PYTHONUTF8=1
root=$(git rev-parse --show-toplevel)
branch=game-state/shiki
py=$(command -v python3 || command -v python)
tmp=$(mktemp -d)
engine="$tmp/engine"
state="$tmp/state"
cleanup() {
  git -C "$root" worktree remove --force "$state" 2>/dev/null || true
  git -C "$root" worktree remove --force "$engine" 2>/dev/null || true
  rm -rf "$tmp"
}
trap cleanup EXIT
if [ "$(git -C "$root" rev-parse --is-shallow-repository)" = true ]; then
  git -C "$root" fetch --unshallow origin
fi
git -C "$root" fetch origin \
  refs/heads/main:refs/remotes/origin/main \
  refs/heads/game-state/shiki:refs/remotes/origin/game-state/shiki
base=$(git -C "$root" rev-parse "refs/remotes/origin/$branch")
git -C "$root" worktree add --detach "$engine" refs/remotes/origin/main
git -C "$root" worktree add --detach "$state" "$base"
cd "$engine"
# Use the actual pending numbered request; never invent a close request.
"$py" - "$state" "$tmp/target.json" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
read = lambda name: json.loads((root / name).read_text(encoding="utf-8"))
req = read("recovery/SESSION_CLOSE.json")
n = req.get("close")
if type(n) is not int or n < 1:
    raise SystemExit("No numbered pending close request; no changes published.")
turn = read("recovery/TURN.json")["id"]
if not turn.startswith(f"s{n:02}.text."):
    raise SystemExit("TURN and close request refer to different sessions.")
pathlib.Path(sys.argv[2]).write_text(json.dumps({"session": n, "turn": turn}), encoding="utf-8")
print(f"Recovering session {n}, terminal turn {turn}")
PY
# Avoid optional semantic-model downloads; the engine supports lexical fallback.
unset NPR_MEANING_MODEL
"$py" -m rpg_engine hot-fold --state-dir "$state" > "$tmp/fold.json"
"$py" -m rpg_engine hot-check --state-dir "$state" > "$tmp/check.json"
"$py" - "$tmp" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
read = lambda name: json.loads((p / name).read_text(encoding="utf-8"))
fold, check, target = map(read, ("fold.json", "check.json", "target.json"))
if fold.get("errors") or not check.get("ok") or fold.get("cursor") != target["turn"]:
    raise SystemExit("Fold/check failed or did not reach terminal turn; no changes published.")
print("All pending turns folded; state verified.")
PY
"$py" -m rpg_engine session-close --state-dir "$state" --pending > "$tmp/close.json"
"$py" -m rpg_engine hot-check --state-dir "$state" > "$tmp/final-check.json"
"$py" - "$state" "$tmp" <<'PY'
import hashlib, json, pathlib, sys
root, tmp = map(pathlib.Path, sys.argv[1:])
def read(base, name):
    return json.loads((base / name).read_text(encoding="utf-8"))
target = read(tmp, "target.json")
n, terminal = target["session"], target["turn"]
result = read(tmp, "close.json")
check = read(tmp, "final-check.json")
pack = read(root, "recovery/NEXT.json")
req = read(root, "recovery/SESSION_CLOSE.json")
idx = read(root, f"archive/session-{n:03}-index.json")
handoff = read(root, f"campaigns/shiki/continuity/SESSION_{n:03}_TO_{n+1:03}_HANDOFF.json")
journal = (root / f"archive/session-{n:03}-turns.jsonl").read_bytes()
rows = [json.loads(line) for line in journal.splitlines() if line.strip()]
expected = f"s{n+1:02}.text.001"
if not (
    result.get("result") == "closed" and check.get("ok")
    and pack.get("cursor") == terminal and pack.get("next_id") == expected
    and not pack.get("fold_errors") and not pack.get("state_errors")
    and req.get("close") is None and req.get("last") == "closed"
    and rows and rows[-1]["id"] == terminal
    and idx.get("count") == len(rows)
    and idx.get("source_sha256") == hashlib.sha256(journal).hexdigest()
    and handoff.get("next_session") == n+1
    and handoff.get("first_live_turn") == expected
    and (root / f"archive/session-{n:03}.md").is_file()
):
    raise SystemExit("Final handoff validation failed; no changes published.")
print(f"Validated {len(rows)} journal records and next turn {expected}.")
PY
# The worktree was clean at creation; stage only engine-generated state paths.
git -C "$state" add -A -- recovery archive memory campaign.sqlite state.json campaigns/shiki/continuity
git -C "$state" diff --cached --quiet && { echo "No state changes to publish."; exit 1; }
# Refuse to overwrite any concurrent live-memory or GM update.
remote=$(git -C "$state" ls-remote origin "refs/heads/$branch" | cut -f1)
[ "$remote" = "$base" ] || { echo "Remote moved; nothing published. Run again from fresh state."; exit 1; }
git -C "$state" commit -m "Recover pending session close using verified local engine"
commit=$(git -C "$state" rev-parse HEAD)
git -C "$state" push origin "HEAD:refs/heads/$branch"
remote=$(git -C "$state" ls-remote origin "refs/heads/$branch" | cut -f1)
[ "$remote" = "$commit" ] || { echo "Push returned but remote tip changed; verify NEXT before play."; exit 1; }
echo "Published verified handoff: $commit"
cat "$state/recovery/SESSION_CLOSE_REPORT.md"

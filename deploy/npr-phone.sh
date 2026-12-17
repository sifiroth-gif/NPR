#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$HOME/npr"
envfile="$HOME/.config/npr/worker.env"
mode="${1:-check}"
case "$mode" in
keys)
  # Read input without echo; write only inside the private guest, never in the
  # repository, terminal history, command line or Android shared storage.
  "$root/venv/bin/python" - "$envfile" <<'PY'
import getpass, os, shlex, sys, warnings
from pathlib import Path
path = Path(sys.argv[1])
# getpass opens the controlling TTY itself, even with a heredoc as stdin.
# Abort rather than falling back to an input method that might echo a key.
warnings.simplefilter("error", getpass.GetPassWarning)
values = {}
for key in ("GH_TOKEN", "DEEPSEEK_API_KEY", "OPENROUTER_API_KEY", "NPR_BRIDGE_KEY"):
    value = getpass.getpass(key + ( " (empty only if existing Actions used DeepSeek fallback)" if key=="NPR_BRIDGE_KEY" else "") + ": ")
    if not value and key != "NPR_BRIDGE_KEY":
        raise SystemExit("Required value missing; previous file unchanged.")
    if "\n" in value or "\r" in value:
        raise SystemExit("Invalid value; previous file unchanged.")
    values[key] = value
tmp = path.with_suffix(".tmp")
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as out:
    for key, value in values.items():
        out.write(key + "=" + shlex.quote(value) + "\n")
os.replace(tmp, path)
print("Credentials stored locally, not activated.")
PY
  ;;
check|run)
  [[ -f "$envfile" ]] || { echo "Run npr-phone keys first." >&2; exit 1; }
  set -a
  source "$envfile"
  set +a
  export GIT_ASKPASS="$root/engine/deploy/git-askpass.sh" GIT_TERMINAL_PROMPT=0
  export NPR_MEANING_MODEL="$root/meaning" NPR_E5_THREADS=2 PYTHONUNBUFFERED=1
  cd "$root/engine"
  args=(--chat "$root/chat" --state "$root/state" --lock "$root/resident.lock")
  [[ "$mode" == run ]] || args+=(--check)
  exec "$root/venv/bin/python" -m rpg_engine.resident "${args[@]}"
  ;;
*) echo "Usage: npr-phone keys|check|run" >&2; exit 2 ;;
esac

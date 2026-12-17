#!/usr/bin/env bash
# Run only INSIDE a dedicated Ubuntu 24.04 PRoot guest on Android.
# No Android root, sudo, systemd, exposed ports, or live transport switch.
set -euo pipefail
umask 077
. /etc/os-release
if [[ "${ID:-}" != ubuntu || "${VERSION_ID:-}" != 24.04 ]]; then
  echo "Use Ubuntu 24.04 in Termux PRoot." >&2; exit 1
fi
if [[ "$(uname -m)" != aarch64 ]]; then
  echo "Expected native ARM64 (aarch64)." >&2; exit 1
fi
if [[ $EUID -ne 0 ]]; then
  echo "Use the default root shell inside PRoot, not Android root." >&2; exit 1
fi
root="$HOME/npr"
origin=https://github.com/sifiroth-gif/NPR.git
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends git ca-certificates python3 python3-venv nodejs nano libgomp1 libatomic1
mkdir -p "$root" "$HOME/.config/npr" "$HOME/.local/bin"
clone() {
  local dir=$1 branch=$2
  if [[ ! -d "$dir/.git" ]]; then
    git clone --filter=blob:none --single-branch --no-checkout --branch "$branch" "$origin" "$dir"
  fi
  [[ "$(git -C "$dir" remote get-url origin)" = "$origin" ]]
}
clone "$root/engine" main
git -C "$root/engine" checkout main
clone "$root/chat" npr/chat
git -C "$root/chat" checkout npr/chat
clone "$root/state" game-state/shiki
git -C "$root/state" sparse-checkout set --no-cone '/*' '!/campaign.sqlite' '!/recovery/sqlite/'
git -C "$root/state" checkout game-state/shiki
for dir in "$root/chat" "$root/state"; do
  git -C "$dir" config user.name "NPR phone worker"
  git -C "$dir" config user.email "npr-phone@users.noreply.github.com"
done
python3 -m venv "$root/venv"
"$root/venv/bin/pip" install --disable-pip-version-check -r "$root/engine/requirements-chat.txt" -r "$root/engine/requirements-meaning.txt"
(cd "$root/engine"; "$root/venv/bin/python" -m rpg_engine meaning-fetch --dir "$root/meaning")
chmod 700 "$root/engine/deploy/git-askpass.sh"
install -m 700 "$root/engine/deploy/npr-phone.sh" "$HOME/.local/bin/npr-phone"
if [[ ! -e "$HOME/.config/npr/worker.env" ]]; then
  install -m 600 "$root/engine/deploy/worker.env.example" "$HOME/.config/npr/worker.env"
fi
# Test actual E5 inference, not just imports. Explicit threads avoid affinity
# requests under PRoot. This consumes no LLM API tokens.
(cd "$root/engine"; NPR_MEANING_MODEL="$root/meaning" NPR_E5_THREADS=2 "$root/venv/bin/python" -c 'from rpg_engine import meaning; e=meaning.encoder(); assert e is not None, "E5 unavailable"; v=e(["query: проверка памяти"]); assert len(v)==1 and len(v[0])>0; print("NPR_PHONE_E5_OK", len(v[0]))')
echo "NPR_PHONE_INSTALLED — no live switch, no API requests. Next: npr-phone keys, then npr-phone check."

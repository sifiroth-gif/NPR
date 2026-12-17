#!/usr/bin/env bash
# Run as the normal Ubuntu login user, not root. Install without activating.
set -euo pipefail
umask 077
if [[ $EUID -eq 0 ]]; then echo "Run as your non-root login user." >&2; exit 1; fi
root="$HOME/npr"
origin=https://github.com/sifiroth-gif/NPR.git
sudo apt-get update
sudo apt-get install -y git python3 python3-venv nodejs ca-certificates
mkdir -p "$root" "$HOME/.config/npr" "$HOME/.config/systemd/user"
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
  git -C "$dir" config user.name "NPR resident"
  git -C "$dir" config user.email "npr-resident@users.noreply.github.com"
done
python3 -m venv "$root/venv"
"$root/venv/bin/pip" install --disable-pip-version-check -r "$root/engine/requirements-chat.txt" -r "$root/engine/requirements-meaning.txt"
(cd "$root/engine"; "$root/venv/bin/python" -m rpg_engine meaning-fetch --dir "$root/meaning")
chmod 700 "$root/engine/deploy/git-askpass.sh"
install -m 600 "$root/engine/deploy/npr-resident.service" "$HOME/.config/systemd/user/npr-resident.service"
if [[ ! -e "$HOME/.config/npr/worker.env" ]]; then
  install -m 600 "$root/engine/deploy/worker.env.example" "$HOME/.config/npr/worker.env"
fi
systemctl --user daemon-reload
echo "Installed, not activated. See docs/RESIDENT_WORKER.md for private credentials, preflight and cutover."

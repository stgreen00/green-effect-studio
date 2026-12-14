#!/bin/bash
# Checks GitHub for a newer Green Effect Studio and installs it in place.
# Safe to run any time. Never touches your settings (config.json), Claude sign-in, logs or videos.
# Prints "updated <old> -> <new>" only when it installed something.
# Run from a temporary copy, so replacing this file during the update can't confuse the running script.
if [ -z "${GES_UPD_COPY:-}" ]; then
  c="$(mktemp)"; cp "$0" "$c"
  GES_UPD_COPY=1 exec bash "$c" "$@"
fi
REPO="stgreen00/green-effect-studio"
BRANCH="main"
DEST="$HOME/GreenEffectStudio"
BIN="$DEST/bin"

local_v="$(cat "$DEST/VERSION" 2>/dev/null | tr -d '[:space:]')"
remote_v="$(curl -fsSL -m 8 "https://raw.githubusercontent.com/${REPO}/${BRANCH}/VERSION" 2>/dev/null | tr -d '[:space:]')"
[ -z "$remote_v" ] && exit 0                 # offline or GitHub unreachable: keep the current version
[ "$remote_v" = "$local_v" ] && exit 0       # already up to date

T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
curl -fsSL -m 180 -o "$T/src.tgz" "https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz" || exit 0
tar -xzf "$T/src.tgz" -C "$T" || exit 0
NEW="$(find "$T" -mindepth 1 -maxdepth 1 -type d | head -1)"
[ -f "$NEW/studio.py" ] && [ -f "$NEW/VERSION" ] || exit 0

old_req="$( { shasum < "$DEST/requirements.txt"; } 2>/dev/null)"
old_app="$( { shasum < "$DEST/droplet.applescript"; } 2>/dev/null)"

rsync -a --exclude "config.json" --exclude "config.backup.json" --exclude ".venv" --exclude ".python" \
  --exclude "bin" --exclude "logs" --exclude ".env" --exclude ".git" "$NEW"/ "$DEST"/ || exit 0
chmod +x "$DEST"/*.sh "$DEST/Install.command" 2>/dev/null
[ -f "$DEST/config.json" ] || cp "$DEST/config.default.json" "$DEST/config.json"

if [ "$old_req" != "$(shasum < "$DEST/requirements.txt")" ]; then
  VIRTUAL_ENV="$DEST/.venv" "$BIN/uv" pip install --quiet --upgrade -r "$DEST/requirements.txt"
fi
if [ "$old_app" != "$(shasum < "$DEST/droplet.applescript")" ]; then
  bash "$DEST/make_app.sh" >/dev/null 2>&1   # the app is a fixed launcher since 1.7.1, so this is rare
fi
echo "updated ${local_v:-unknown} -> ${remote_v}"

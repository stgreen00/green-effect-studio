#!/bin/bash
# Builds the "Green Effect Studio" app (a fixed launcher, see droplet.applescript) with the podcast logo as its icon.
# Lives in the Applications folder, never on the Desktop.
# - Every existing copy in /Applications or ~/Applications is refreshed in place, so Dock icons keep working.
# - If there is none, it's created in /Applications (or ~/Applications if that isn't allowed).
# - An old copy on the Desktop is removed once the Applications copy is in place.
# Prints the app's path on success.
DEST="$HOME/GreenEffectStudio"
NAME="Green Effect Studio.app"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
NEW="$T/$NAME"
osacompile -o "$NEW" "$DEST/droplet.applescript" || exit 1
( # icon from the podcast logo (cosmetic, skipped if anything fails)
  I="$T/icon.iconset"; mkdir "$I"
  sips -p 900 900 --padColor 000000 "$DEST/assets/logo.png" --out "$T/sq.png" >/dev/null
  for s in 16 32 128 256 512; do
    sips -z $s $s "$T/sq.png" --out "$I/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$T/sq.png" --out "$I/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$I" -o "$NEW/Contents/Resources/applet.icns"
) >/dev/null 2>&1 || true

ours() { [ -f "$1/Contents/Resources/Scripts/main.scpt" ] && [ -x "$1/Contents/MacOS/applet" ]; }
put() { # copy into place, keeping the folder itself so Dock icons still point at it
  mkdir -p "$1" && rsync -a --delete "$NEW"/ "$1"/ && touch "$1"
}

done_path=""
failed=0
for p in "/Applications/$NAME" "$HOME/Applications/$NAME"; do
  if [ -d "$p" ] && ours "$p"; then
    if put "$p"; then [ -z "$done_path" ] && done_path="$p"; else failed=1; fi
  fi
done
if [ -z "$done_path" ]; then
  if [ -w "/Applications" ] && put "/Applications/$NAME"; then
    done_path="/Applications/$NAME"
  elif put "$HOME/Applications/$NAME"; then
    done_path="$HOME/Applications/$NAME"
  else
    exit 1
  fi
fi
# The app used to be made on the Desktop. Take that copy away now it's in Applications (best effort).
D="$HOME/Desktop/$NAME"
[ -d "$D" ] && ours "$D" && rm -rf "$D" 2>/dev/null
mkdir -p "$DEST/logs"
echo "$(date '+%Y-%m-%d %H:%M') app at ${done_path} (refresh failed elsewhere: ${failed})" >> "$DEST/logs/app.log"
echo "$done_path"
[ "$failed" = 0 ]

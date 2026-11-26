#!/bin/bash
# Builds the "Green Effect Studio" app on the Desktop (drop target) with the podcast logo as its icon.
DEST="$HOME/GreenEffectStudio"
APP="$HOME/Desktop/Green Effect Studio.app"
rm -rf "$APP"
osacompile -o "$APP" "$DEST/droplet.applescript" || exit 1
( # icon from the podcast logo (cosmetic, skipped if anything fails)
  T="$(mktemp -d)"; I="$T/icon.iconset"; mkdir "$I"
  sips -p 900 900 --padColor 000000 "$DEST/assets/logo.png" --out "$T/sq.png" >/dev/null
  for s in 16 32 128 256 512; do
    sips -z $s $s "$T/sq.png" --out "$I/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$T/sq.png" --out "$I/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$I" -o "$APP/Contents/Resources/applet.icns" && touch "$APP"
  rm -rf "$T"
) >/dev/null 2>&1 || true
exit 0

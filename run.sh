#!/bin/bash
# Started by the desktop app. Checks for an update, then processes each video in the background.
DEST="$HOME/GreenEffectStudio"
export GES_FFMPEG="$DEST/bin/ffmpeg" GES_FFPROBE="$DEST/bin/ffprobe" GES_NOTIFY=1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false
mkdir -p "$DEST/logs"

notify() { osascript -e "display notification \"$1\" with title \"Green Effect Studio\" sound name \"$2\"" >/dev/null 2>&1; }

# Auto-update (quietly skipped when offline). After an update, restart with the new version.
if [ -z "${GES_UPDATED:-}" ]; then
  result="$(bash "$DEST/update.sh" 2>>"$DEST/logs/update.log")"
  if [ -n "$result" ]; then
    echo "$(date '+%Y-%m-%d %H:%M') $result" >> "$DEST/logs/update.log"
    notify "Updated to version $(cat "$DEST/VERSION"). Starting your episode…" "Pop"
    GES_UPDATED=1 exec bash "$DEST/run.sh" "$@"
  fi
fi

for f in "$@"; do
  name="$(basename "$f")"
  log="$DEST/logs/$(date +%Y-%m-%d_%H%M) - ${name%.*}.log"
  notify "Working on ${name}. You can keep using your Mac." "Pop"
  # caffeinate keeps the Mac awake until the episode is finished
  if caffeinate -i "$DEST/.venv/bin/python" "$DEST/studio.py" "$f" >"$log" 2>&1; then
    notify "Done: ${name}. Your episode and shorts are ready." "Glass"
  else
    osascript <<EOF >/dev/null 2>&1
set r to button returned of (display dialog "Something went wrong with ${name}.

Click Show Details and send that file to Claude." with title "Green Effect Studio" buttons {"OK", "Show Details"} default button 2 with icon caution)
if r is "Show Details" then do shell script "open -e " & quoted form of "${log}"
EOF
  fi
done

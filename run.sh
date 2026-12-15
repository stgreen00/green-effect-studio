#!/bin/bash
# Started by the desktop app. Opens the progress window, checks for an update, then processes each video.
DEST="$HOME/GreenEffectStudio"
PY="$DEST/.venv/bin/python"
SD="$DEST/logs/status"
export GES_FFMPEG="$DEST/bin/ffmpeg" GES_FFPROBE="$DEST/bin/ffprobe" GES_NOTIFY=1
# The app's own ffmpeg comes first, so any tool that looks for plain "ffmpeg" finds it.
export PATH="$DEST/bin:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export HF_HUB_DISABLE_TELEMETRY=1 TOKENIZERS_PARALLELISM=false
mkdir -p "$DEST/logs" "$SD"

# 1.11.1: macOS can hand a dropped file over by its ID (for example /.vol/16777234/75569), without its name.
# Swap each one for its real path, so the episode gets the recording's real name.
if [ $# -gt 0 ] && [ -x "$PY" ] && [ -f "$DEST/progress.py" ]; then
  fixed=""
  for f in "$@"; do
    r="$("$PY" "$DEST/progress.py" realpath "$f" 2>/dev/null)"
    [ -n "$r" ] && [ -e "$r" ] || r="$f"
    fixed="${fixed}${r}
"
  done
  set --
  while IFS= read -r line; do
    [ -n "$line" ] && set -- "$@" "$line"
  done <<EOF
${fixed}
EOF
fi

notify() { osascript -e "display notification \"$1\" with title \"Green Effect Studio\" sound name \"$2\"" >/dev/null 2>&1; }

# Progress window: a page on this Mac only. Start it if it isn't running; open it unless it's already open.
ping_ui() {
  port="$(cat "$SD/server.port" 2>/dev/null)"
  [ -n "$port" ] && curl -fsS -m 1 "http://127.0.0.1:${port}/api/ping" 2>/dev/null
}
show_progress() {
  [ -x "$PY" ] && [ -f "$DEST/progress.py" ] || return 0
  if ! ping_ui | grep -q green-effect-studio; then
    rm -f "$SD/server.port"
    nohup "$PY" "$DEST/progress.py" serve >>"$DEST/logs/progress.log" 2>&1 &
    i=0
    while [ $i -lt 30 ] && ! ping_ui | grep -q green-effect-studio; do sleep 0.2; i=$((i+1)); done
  fi
  info="$(ping_ui)" || return 0
  port="$(cat "$SD/server.port" 2>/dev/null)"
  # Someone looked at the page in the last 6 seconds: it's already open, don't add another tab.
  age="$(printf '%s' "$info" | sed -n 's/.*"viewer_age": *\([0-9]*\).*/\1/p')"
  if [ -z "$age" ] || [ "$age" -gt 6 ]; then
    open "http://127.0.0.1:${port}/"
  fi
}

# Add every video to the queue right away, so the window shows them while the update check runs.
# The ids are passed on when the script restarts itself after an update.
if [ -z "${GES_IDS:-}" ]; then
  stamp="$(date +%Y%m%d-%H%M%S)"
  n=0
  GES_IDS=""
  for f in "$@"; do
    n=$((n+1))
    id="${stamp}-${n}"
    [ -x "$PY" ] && "$PY" "$DEST/progress.py" mark "$SD/${id}.json" state=queued "video=${f}" "owner=$$" 2>/dev/null
    GES_IDS="${GES_IDS}${id} "
  done
  export GES_IDS
fi
show_progress

# Auto-update (quietly skipped when offline). After an update, restart with the new version.
if [ -z "${GES_UPDATED:-}" ]; then
  result="$(bash "$DEST/update.sh" 2>>"$DEST/logs/update.log")"
  if [ -n "$result" ]; then
    echo "$(date '+%Y-%m-%d %H:%M') $result" >> "$DEST/logs/update.log"
    notify "Updated to version $(cat "$DEST/VERSION"). Starting your episode…" "Pop"
    # Restart the progress window too, so it runs the new version.
    pkill -f "$DEST/progress.py serve" >/dev/null 2>&1
    rm -f "$SD/server.port"
    GES_UPDATED=1 exec bash "$DEST/run.sh" "$@"
  fi
fi

for f in "$@"; do
  id="${GES_IDS%% *}"; GES_IDS="${GES_IDS#* }"
  [ -z "$id" ] && id="$(date +%Y%m%d-%H%M%S)-x"
  name="$(basename "$f")"
  log="$DEST/logs/$(date +%Y-%m-%d_%H%M) - ${name%.*}.log"
  # GES_STUDIO_ARGS: extra options from the progress window (for example --sound-test). Plain words only.
  extra="${GES_STUDIO_ARGS:-}"
  export GES_STATUS="$SD/${id}.json"
  [ -x "$PY" ] && "$PY" "$DEST/progress.py" mark "$GES_STATUS" "log=${log}" 2>/dev/null
  case "$extra" in
    *sound-test*) notify "Making a sound test for ${name}. About a minute." "Pop" ;;
    *) notify "Working on ${name}. Progress is in your browser." "Pop" ;;
  esac
  # caffeinate keeps the Mac awake until the episode is finished
  if caffeinate -i "$PY" "$DEST/studio.py" "$f" $extra >"$log" 2>&1; then
    case "$extra" in
      *sound-test*) notify "Sound test ready: 5 versions to compare." "Glass" ;;
      *) notify "Done: ${name}. Your episode and shorts are ready." "Glass" ;;
    esac
  else
    # studio.py records the error itself; this catches a crash before it could.
    if [ -x "$PY" ] && ! grep -q '"state": "failed"' "$GES_STATUS" 2>/dev/null; then
      "$PY" "$DEST/progress.py" mark "$GES_STATUS" state=failed "error=Stopped unexpectedly. See the full log." 2>/dev/null
    fi
    show_progress
    port="$(cat "$SD/server.port" 2>/dev/null)"
    osascript <<EOF >/dev/null 2>&1
set r to button returned of (display dialog "Something went wrong with ${name}.

The progress window shows what happened and has a Try again button." with title "Green Effect Studio" buttons {"Show the log", "Show progress"} default button 2 with icon caution)
if r is "Show the log" then
  do shell script "open -e " & quoted form of "${log}"
else if "${port}" is not "" then
  open location "http://127.0.0.1:${port}/"
end if
EOF
  fi
done
unset GES_STATUS

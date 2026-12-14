#!/bin/bash
# Green Effect Studio — double-click to install. No password, nothing to type.
set -uo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/GreenEffectStudio"
BIN="$DEST/bin"
APPNAME="Green Effect Studio"
G="\033[1;32m"; R="\033[1;31m"; N="\033[0m"
say()  { printf "\n${G}▶ %s${N}\n" "$1"; }
fail() {
  printf "\n${R}✖ %s${N}\n" "$1"
  osascript -e "display dialog \"Install stopped: $1\n\nTake a screenshot of the Terminal window and send it to Claude.\" with title \"$APPNAME\" buttons {\"OK\"} with icon stop" >/dev/null 2>&1
  exit 1
}
clear
printf "${G}The Green Effect Studio — installer (version $(cat "$SRC/VERSION" 2>/dev/null))${N}\nThis takes about 10–15 minutes. You don't need to type anything.\n"

[[ "$(uname -s)" == "Darwin" ]] || fail "This installer is for a Mac."
[[ "$(uname -m)" == "arm64" ]] || fail "This needs a Mac with an Apple chip (M1 or newer)."

say "1/6  Copying the app to your home folder"
mkdir -p "$DEST" "$BIN" "$DEST/logs"
if [ "$SRC" != "$DEST" ]; then
  [ -f "$DEST/config.json" ] && cp "$DEST/config.json" "$DEST/config.backup.json" && echo "Your settings are kept (a copy is saved as config.backup.json)."
  rsync -a --exclude ".venv" --exclude ".python" --exclude ".env" --exclude "bin" --exclude "logs" \
    --exclude ".git" --exclude "config.json" --exclude "config.backup.json" "$SRC"/ "$DEST"/ || fail "Couldn't copy the app files."
fi
[ -f "$DEST/config.json" ] || cp "$DEST/config.default.json" "$DEST/config.json"
chmod +x "$DEST"/*.sh "$DEST/Install.command"

say "2/6  Video engine (ffmpeg)"
if [ ! -x "$BIN/ffmpeg" ] || [ ! -x "$BIN/ffprobe" ]; then
  T="$(mktemp -d)"
  for tool in ffmpeg ffprobe; do
    echo "Downloading ${tool}…"
    curl -fL --progress-bar -o "$T/$tool.zip" \
      "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/$tool.zip" || fail "Couldn't download $tool."
    unzip -o -q "$T/$tool.zip" -d "$BIN" || fail "Couldn't unpack $tool."
  done
  chmod +x "$BIN/ffmpeg" "$BIN/ffprobe"
  xattr -cr "$BIN" 2>/dev/null || true
fi
FILTERS="$("$BIN/ffmpeg" -hide_banner -filters 2>/dev/null)" || fail "The video engine won't start."
[[ "$FILTERS" == *" subtitles "* && "$FILTERS" == *" arnndn "* ]] || fail "The video engine is missing caption support."
echo "Video engine OK."

say "3/6  Python (private copy, doesn't touch the rest of your Mac)"
if [ ! -x "$BIN/uv" ]; then
  T="$(mktemp -d)"
  curl -fsSL -o "$T/uv.tgz" "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-apple-darwin.tar.gz" || fail "Couldn't download the Python installer."
  tar -xzf "$T/uv.tgz" -C "$T" || fail "Couldn't unpack the Python installer."
  cp "$T"/uv-aarch64-apple-darwin/uv "$BIN/uv" && chmod +x "$BIN/uv"
fi
export UV_PYTHON_INSTALL_DIR="$DEST/.python"
[ -x "$DEST/.venv/bin/python" ] || "$BIN/uv" venv --quiet --python 3.12 "$DEST/.venv" || fail "Couldn't set up Python."

say "4/6  Transcription + face-tracking tools (a few minutes)"
VIRTUAL_ENV="$DEST/.venv" "$BIN/uv" pip install --quiet --upgrade -r "$DEST/requirements.txt" \
  || fail "Couldn't install the transcription tools."
echo "Downloading the transcription model (about 1.6 GB, one time only)…"
"$DEST/.venv/bin/python" -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/whisper-large-v3-turbo')" \
  || fail "Couldn't download the transcription model. Check your internet and double-click the installer again."

say "5/6  The app (in your Applications folder)"
echo "If your Mac asks to let Terminal update or delete other apps, click Allow."
APPPATH="$(bash "$DEST/make_app.sh")"
[ -n "$APPPATH" ] || fail "Couldn't create the app in your Applications folder."
echo "'$APPNAME' is in $(dirname "$APPPATH"). Drag it onto your Dock if you like."
open -R "$APPPATH" >/dev/null 2>&1 || true

say "6/6  Claude (picks your shorts + writes show notes — uses your Claude subscription)"
CLAUDE="$(command -v claude || true)"
[ -z "$CLAUDE" ] && [ -x "$HOME/.local/bin/claude" ] && CLAUDE="$HOME/.local/bin/claude"
if [ -z "$CLAUDE" ]; then
  echo "Installing Claude Code…"
  curl -fsSL https://claude.ai/install.sh | bash || fail "Couldn't install Claude Code."
  CLAUDE="$HOME/.local/bin/claude"
fi
if (cd "$DEST/logs" && echo "Reply with the word OK" | perl -e 'alarm 90; exec @ARGV' "$CLAUDE" -p >/dev/null 2>&1); then
  echo "Claude is connected."
  NEED_LOGIN=0
else
  NEED_LOGIN=1
fi

printf "\n${G}✔ All set.${N}\n"
if [ "$NEED_LOGIN" = 1 ]; then
  osascript <<EOF >/dev/null 2>&1
display dialog "Last step: sign in to Claude (one time).

A Claude window will open. Press Return to accept each choice, then sign in on the web page that opens. When it says you're signed in, close that window.

After that, drag a video onto '$APPNAME' (in your Applications folder or Dock)." with title "$APPNAME" buttons {"Sign in to Claude"} default button 1
tell application "Terminal" to do script "'$CLAUDE'"
EOF
else
  osascript -e "display dialog \"Installed! Future updates install themselves.\n\n'$APPNAME' is in your Applications folder (a Finder window shows it). Drag it onto your Dock, then drop a recording on it or click it.\" with title \"$APPNAME\" buttons {\"Great\"} default button 1" >/dev/null 2>&1
fi
echo "You can close this window."

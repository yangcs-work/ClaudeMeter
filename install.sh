#!/bin/bash
# Install ClaudeMeter: creates its own Python environment and starts it at login.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.claudemeter"
SUPPORT="${CLAUDEMETER_HOME:-$HOME/Library/Application Support/ClaudeMeter}"
VENV="$SUPPORT/venv"
LOG_DIR="$HOME/Library/Logs/ClaudeMeter"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="${PYTHON:-python3}"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "ClaudeMeter only runs on macOS." >&2; exit 1
fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "python3 not found. Install it with: xcode-select --install  (or brew install python)" >&2; exit 1
fi
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "ClaudeMeter needs Python 3.9 or newer ($("$PY" --version) found)." >&2; exit 1
fi

echo "→ Creating Python environment in $VENV"
mkdir -p "$SUPPORT" "$LOG_DIR" "$HOME/Library/LaunchAgents"
"$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -r "$DIR/requirements.txt"

xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

echo "→ Registering login item ($PLIST)"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$(xml "$VENV/bin/python")</string>
        <string>$(xml "$DIR/claudemeter.py")</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>StandardOutPath</key><string>$(xml "$LOG_DIR/claudemeter.log")</string>
    <key>StandardErrorPath</key><string>$(xml "$LOG_DIR/claudemeter.err")</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo
echo "✓ ClaudeMeter is running — look for the gauge icon in your menu bar."
echo "  macOS may ask to let Python read the \"Claude Code-credentials\" Keychain item: choose Always Allow."
echo "  Logs: $LOG_DIR   ·   Uninstall: ./uninstall.sh"

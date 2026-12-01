#!/bin/bash
# Stop ClaudeMeter and remove its login item. Add --purge to also delete its settings, cache and logs.
LABEL="com.claudemeter"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "✓ ClaudeMeter stopped and removed from login items."

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$HOME/Library/Application Support/ClaudeMeter" "$HOME/Library/Logs/ClaudeMeter"
  echo "✓ Settings, cache and logs deleted."
else
  echo "  Settings and activity cache kept in ~/Library/Application Support/ClaudeMeter (use --purge to delete)."
fi

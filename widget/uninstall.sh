#!/bin/bash
# Stop the widget and remove it from login.
AGENT="$HOME/Library/LaunchAgents/local.jobfinder.widget.plist"
pkill -x JobFinderWidget 2>/dev/null || true
launchctl bootout "gui/$(id -u)" "$AGENT" 2>/dev/null || true
rm -f "$AGENT"
rm -rf "$HOME/Applications/Job Finder Widget.app"
echo "Widget removed."

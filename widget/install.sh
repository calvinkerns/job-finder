#!/bin/bash
# Build the desktop widget, install it to ~/Applications, and start it now and at every login.
set -euo pipefail
cd "$(dirname "$0")"
APP="$HOME/Applications/Job Finder Widget.app"
AGENT="$HOME/Library/LaunchAgents/local.jobfinder.widget.plist"

echo "Building..."
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
swiftc -O -swift-version 5 -o "$APP/Contents/MacOS/JobFinderWidget" JobFinderWidget.swift
cp Info.plist "$APP/Contents/Info.plist"
ICON="$HOME/Desktop/Job Finder.app/Contents/Resources/AppIcon.icns"
[ -f "$ICON" ] && cp "$ICON" "$APP/Contents/Resources/AppIcon.icns"
codesign --force --sign - "$APP" >/dev/null

echo "Starting at login..."
mkdir -p "$(dirname "$AGENT")"
cat > "$AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.jobfinder.widget</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/open</string><string>-a</string><string>$APP</string></array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
PLIST

pkill -x JobFinderWidget 2>/dev/null || true
launchctl bootout "gui/$(id -u)" "$AGENT" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENT"
echo "Installed: $APP"

#!/bin/bash
# Removes Babel completely:   bash uninstall.sh
# This deletes your dictation history too - copy ~/.babel/history.jsonl first to keep it.
launchctl bootout "gui/$(id -u)/com.local.babel" >/dev/null 2>&1 || true
pkill -x Babel >/dev/null 2>&1 || true
rm -f "${HOME}/Library/LaunchAgents/com.local.babel.plist"
rm -rf "/Applications/Babel.app" "${HOME}/Applications/Babel.app" "${HOME}/.babel"
tccutil reset All com.local.babel >/dev/null 2>&1 || true
echo "Babel removed."

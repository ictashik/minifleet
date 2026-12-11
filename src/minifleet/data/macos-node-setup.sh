#!/bin/bash
# minifleet: one-time settings that keep a Mac healthy as an always-on model server. Needs admin rights.
# Run from the controller with `minifleet node-setup [nodes]` (it copies this file over and runs it with sudo),
# or on the Mac itself:  sudo bash macos-node-setup.sh [--no-weekly-restart]
#
# What it changes (nothing is deleted except macOS's sleep image):
#   - Spotlight indexing off (it re-reads model files and fills "System Data");
#   - never sleep, no hibernation file, restart automatically after a power cut, wake on LAN;
#   - no automatic macOS update downloads or installs (they fill the disk and restart the Mac mid-job);
#   - a weekly restart, Sunday 04:30, which clears the temporary system data that macOS lets grow.
# Undo: sudo mdutil -a -i on; sudo pmset -a restoredefaults;
#       sudo launchctl bootout system /Library/LaunchDaemons/local.minifleet.weekly-restart.plist && sudo rm that file
set -u
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
[ "$(uname -s)" = Darwin ] || { echo "This script is for macOS."; exit 1; }
WEEKLY=1
for a in "$@"; do case "$a" in --no-weekly-restart) WEEKLY=0 ;; *) echo "unknown option $a"; exit 1 ;; esac; done
before=$(df -k /System/Volumes/Data | awk 'NR==2{print $4}')

echo "== Spotlight indexing off"
mdutil -a -i off 2>&1 | grep -v '^$' | head -3

echo "== Power: never sleep, no hibernation file, restart after a power cut, wake on LAN"
pmset -a sleep 0 disksleep 0 displaysleep 0 powernap 0 autorestart 1 womp 1 hibernatemode 0
rm -f /private/var/vm/sleepimage

echo "== No automatic macOS update downloads or installs"
defaults write /Library/Preferences/com.apple.SoftwareUpdate AutomaticDownload -bool false
defaults write /Library/Preferences/com.apple.SoftwareUpdate AutomaticallyInstallMacOSUpdates -bool false

P=/Library/LaunchDaemons/local.minifleet.weekly-restart.plist
if [ "$WEEKLY" = 1 ]; then
  echo "== Weekly restart, Sunday 04:30"
  cat > "$P" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.minifleet.weekly-restart</string>
  <key>ProgramArguments</key><array><string>/sbin/shutdown</string><string>-r</string><string>now</string></array>
  <key>StartCalendarInterval</key><dict><key>Weekday</key><integer>0</integer><key>Hour</key><integer>4</integer><key>Minute</key><integer>30</integer></dict>
</dict>
</plist>
EOF
  chown root:wheel "$P"; chmod 644 "$P"; plutil -lint "$P" >/dev/null
  launchctl bootout system "$P" 2>/dev/null; launchctl bootstrap system "$P" && echo "weekly restart scheduled"
fi

after=$(df -k /System/Volumes/Data | awk 'NR==2{print $4}')
echo "== done: freed about $(( (after-before)/1048576 )) GB, free now $(df -h /System/Volumes/Data | awk 'NR==2{print $4}')"

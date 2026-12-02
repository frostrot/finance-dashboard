#!/bin/zsh
# Stop and remove the background services. Your data in data/ is untouched.
for n in com.finboard.server com.finboard.tick com.finboard.nightly com.finboard.watch com.finance.server com.finance.tick com.finance.nightly; do
  launchctl bootout gui/$(id -u)/$n 2>/dev/null; rm -f ~/Library/LaunchAgents/$n.plist
done
echo "services removed"

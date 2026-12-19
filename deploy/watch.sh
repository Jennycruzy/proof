#!/bin/sh
# Every ten minutes: ask the site for its own health and write one line when something is wrong.
# It only reports. systemd restarts a crashed service; a race in progress is never cut off from here.
log=/var/log/proof/watch.log
now=$(date -u +%FT%TZ)
body=$(curl -sf -m 15 http://127.0.0.1:8790/api/health) || { echo "$now DOWN no healthy reply" >> "$log"; exit 0; }
case "$body" in
  *'"ok":true'*) ;;
  *) echo "$now WARN $body" >> "$log" ;;
esac
for s in proof-relay proof-sandbox proof-firewall; do
  systemctl is-active -q "$s" || echo "$now DOWN $s" >> "$log"
done
date -u +%FT%TZ > /var/log/proof/watch.last

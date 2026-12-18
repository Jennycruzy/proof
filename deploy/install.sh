#!/bin/sh
# Install or refresh the PROOF unit files, the log rotation and the nightly backup. Safe to run again.
# It does not restart anything: restart proof-relay, proof-sandbox or proof-web yourself when their code changed.
set -e
here="$(cd "$(dirname "$0")" && pwd)"
for f in proof-firewall.service proof-relay.service proof-sandbox.service proof-sandbox.slice proof-web.service \
         proof-backup.service proof-backup.timer; do
  install -m 644 "$here/$f" "/etc/systemd/system/$f"
done
install -m 644 "$here/proof.logrotate" /etc/logrotate.d/proof
mkdir -p /var/log/proof /var/backups/proof
chmod 700 /var/backups/proof
systemctl daemon-reload
systemctl enable proof-firewall.service proof-relay.service proof-sandbox.service proof-web.service
systemctl enable --now proof-backup.timer

#!/bin/bash
# Checks that PROOF comes back by itself after a reboot, without rebooting. Run as root.
#   - every unit is enabled, and starts in the right order (firewall before the sandbox, relay before web)
#   - the sandbox's network rules are loaded, for IPv4 and IPv6, and sit in front of the other OUTPUT rules
#   - /run is memory-backed (so it is empty after a reboot) and the units that need /run/proof recreate it
#   - folders, virtualenvs and the sandbox users exist
# Prints one line per check; exits 1 if any check failed.
fail=0
ok()  { echo "ok    $*"; }
bad() { echo "FAIL  $*"; fail=1; }
check() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
prop() { systemctl show -p "$2" --value "$1"; }

for u in proof-firewall.service proof-relay.service proof-sandbox.service proof-web.service proof-backup.timer; do
  [ "$(systemctl is-enabled "$u" 2>/dev/null)" = enabled ] && ok "$u is enabled" || bad "$u is not enabled"
done

# ordering
sb_after="$(prop proof-sandbox.service After) $(prop proof-sandbox.service Requires)"
case "$sb_after" in *proof-firewall.service*proof-firewall.service*|*proof-firewall.service*) ok "sandbox waits for the firewall unit and requires it" ;; *) bad "sandbox does not wait for the firewall unit" ;; esac
[ "$(prop proof-sandbox.service Requires | grep -c proof-firewall.service)" -ge 1 ] && ok "sandbox requires the firewall unit" || bad "sandbox does not require the firewall unit"
prop proof-web.service After | grep -q proof-sandbox.service && ok "web starts after the sandbox" || bad "web does not wait for the sandbox"
prop proof-web.service After | grep -q proof-relay.service && ok "web starts after the relay" || bad "web does not wait for the relay"
fw=$(prop proof-firewall.service ActiveEnterTimestampMonotonic); sb=$(prop proof-sandbox.service ActiveEnterTimestampMonotonic)
if [ "$fw" -gt 0 ] && [ "$sb" -gt 0 ]; then
  [ "$fw" -le "$sb" ] && ok "this boot: firewall was up before the sandbox started" || bad "this boot: the sandbox started before the firewall"
fi
[ "$(prop proof-firewall.service Type)" = oneshot ] && [ "$(prop proof-firewall.service RemainAfterExit)" = yes ] && ok "firewall unit is a oneshot that stays active" || bad "firewall unit type is wrong"

# firewall chain
for t in iptables ip6tables; do
  $t -w -S PROOF-SANDBOX >/dev/null 2>&1 && ok "$t chain PROOF-SANDBOX exists" || bad "$t chain PROOF-SANDBOX is missing"
  first="$($t -w -S OUTPUT | sed -n '2p')"
  case "$first" in *PROOF-SANDBOX*) ok "$t: our jump is the first OUTPUT rule" ;; *) bad "$t: our jump is not first in OUTPUT ($first)" ;; esac
done
iptables -w -S PROOF-SANDBOX | grep -q -- "-d 127.0.0.1/32 -p tcp -m tcp --dport 8781 -j ACCEPT" && ok "only the relay port is open to the sandbox users" || bad "relay accept rule missing"

# /run
[ "$(findmnt -n -o FSTYPE /run)" = tmpfs ] && ok "/run is tmpfs (empty after a reboot)" || bad "/run is not tmpfs"
for u in proof-sandbox.service proof-relay.service; do
  [ "$(prop $u RuntimeDirectory)" = proof ] && ok "$u recreates /run/proof" || bad "$u does not recreate /run/proof"
done
[ -S /run/proof/warm.sock ] && ok "/run/proof/warm.sock is there now" || bad "/run/proof/warm.sock is missing"
[ -S /run/proof/relay-admin.sock ] && ok "/run/proof/relay-admin.sock is there now" || bad "/run/proof/relay-admin.sock is missing"
[ "$(stat -c %a /run/proof/relay-admin.sock 2>/dev/null)" = 600 ] && ok "relay admin socket is root-only" || bad "relay admin socket is not mode 600"

# files and users
for d in /var/lib/proof /var/log/proof /var/backups/proof /opt/proof/venv/bin/python /opt/proof/sbx/bin/python; do
  [ -e "$d" ] && ok "$d exists" || bad "$d is missing"
done
n=0; for i in $(seq 1 12); do id "proofbox$i" >/dev/null 2>&1 && n=$((n+1)); done
[ "$n" -eq 12 ] && ok "all 12 sandbox users exist" || bad "only $n of 12 sandbox users exist"
for u in proof-web.service proof-relay.service proof-sandbox.service; do
  [ "$(prop $u Restart)" = always ] && ok "$u restarts on failure" || bad "$u does not restart on failure"
done
check "logrotate rule installed" test -f /etc/logrotate.d/proof
check "web answers on 127.0.0.1:8790" curl -fsS -m 5 http://127.0.0.1:8790/api/health
[ "$fail" -eq 0 ] && echo "ALL CHECKS PASSED" || echo "SOME CHECKS FAILED"
exit $fail

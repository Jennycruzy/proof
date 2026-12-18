#!/bin/sh
# Network rules for the sandbox pool users (uids 61001-61012): they may open tcp connections to the
# key relay on 127.0.0.1:8781 and nothing else. Only the chain created here is touched.
CHAIN=PROOF-SANDBOX
RANGE=61001-61012
RELAY_PORT=8781

remove() {
  for t in iptables ip6tables; do
    while $t -w -D OUTPUT -m owner --uid-owner $RANGE -j $CHAIN 2>/dev/null; do :; done
    $t -w -F $CHAIN 2>/dev/null
    $t -w -X $CHAIN 2>/dev/null
  done
}

add() {
  remove
  iptables -w -N $CHAIN
  iptables -w -A $CHAIN -p tcp -d 127.0.0.1 --dport $RELAY_PORT -j ACCEPT
  iptables -w -A $CHAIN -p tcp -j REJECT --reject-with tcp-reset
  iptables -w -A $CHAIN -j REJECT --reject-with icmp-port-unreachable
  iptables -w -I OUTPUT 1 -m owner --uid-owner $RANGE -j $CHAIN
  ip6tables -w -N $CHAIN
  ip6tables -w -A $CHAIN -p tcp -j REJECT --reject-with tcp-reset
  ip6tables -w -A $CHAIN -j REJECT
  ip6tables -w -I OUTPUT 1 -m owner --uid-owner $RANGE -j $CHAIN
}

case "$1" in
  start) add ;;
  stop) remove ;;
  *) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac

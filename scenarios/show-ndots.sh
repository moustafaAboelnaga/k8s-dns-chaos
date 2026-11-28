#!/usr/bin/env bash
# ndots:5 amplification: resolve the same service three ways, then look at what hit the DNS server.
cd "$(dirname "$0")/.." && [ -f kubeconfig ] && export KUBECONFIG="${KUBECONFIG:-$PWD/kubeconfig}"
ctl() { kubectl -n shop exec deploy/dnschaos -- python3 /app/dnschaos.py ctl "$@"; }
ctl reset >/dev/null
for n in catalog catalog.shop.svc.cluster.local catalog.shop.svc.cluster.local. ; do
  echo ">> getent hosts $n"
  kubectl -n shop exec deploy/frontend-naive -- python3 -c "import socket,sys;print(socket.getaddrinfo('$n',None,socket.AF_INET)[0][4][0])"
  sleep 1
done
echo; echo ">> queries dnschaos saw (A/AAAA per candidate name):"
./chaos names

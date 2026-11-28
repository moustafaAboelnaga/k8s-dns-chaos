#!/usr/bin/env bash
# Live dashboard (runs inside the loadgen pod). Ctrl-C exits the dashboard, the load keeps running.
cd "$(dirname "$0")"
[ -f kubeconfig ] && export KUBECONFIG="${KUBECONFIG:-$PWD/kubeconfig}"
exec kubectl -n shop exec -it deploy/loadgen -- python3 /app/dashboard.py "$@"

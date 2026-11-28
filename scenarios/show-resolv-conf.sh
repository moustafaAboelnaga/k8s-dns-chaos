#!/usr/bin/env bash
# What a pod actually sees: nameserver, search list, ndots.
cd "$(dirname "$0")/.." && [ -f kubeconfig ] && export KUBECONFIG="${KUBECONFIG:-$PWD/kubeconfig}"
echo "--- frontend-naive /etc/resolv.conf"; kubectl -n shop exec deploy/frontend-naive -- cat /etc/resolv.conf
echo; echo "--- frontend-resilient /etc/resolv.conf"; kubectl -n shop exec deploy/frontend-resilient -- cat /etc/resolv.conf

#!/usr/bin/env bash
# Experiment 4: while DNS is broken, a backend gets redeployed (routine rollout).
# Hypothesis: pooled loses its connection and must resolve again -> it joins the failures. cached survives (ClusterIP is stable).
cd "$(dirname "$0")/.." && [ -f kubeconfig ] && export KUBECONFIG="${KUBECONFIG:-$PWD/kubeconfig}"
kubectl -n shop rollout restart deploy/catalog && kubectl -n shop rollout status deploy/catalog

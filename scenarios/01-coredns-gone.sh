#!/usr/bin/env bash
# Experiment 1: the cluster DNS disappears (all CoreDNS pods gone).
# Hypothesis: every variant that resolves per request fails; pooled and cached keep working.
cd "$(dirname "$0")/.." && ./chaos coredns 0

#!/usr/bin/env bash
# Experiment 3: 30% of DNS queries vanish (conntrack races, overloaded CoreDNS, lossy network).
# Hypothesis: naive sees 5-10s stalls on the glibc resolver timeout; retries + short timeouts recover.
cd "$(dirname "$0")/.." && ./chaos drop "${1:-0.3}"

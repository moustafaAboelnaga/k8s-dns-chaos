#!/usr/bin/env bash
# Experiment 2: DNS answers, but 2 seconds late.
# Hypothesis: nothing "fails", but naive latency jumps by 2s per lookup; the variant with a 1s resolver timeout now fails.
cd "$(dirname "$0")/.." && ./chaos delay "${1:-2000}"

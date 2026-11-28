#!/usr/bin/env python3
"""Live terminal dashboard. Run inside the loadgen pod:
   kubectl -n shop exec -it deploy/loadgen -- python3 /app/dashboard.py
"""
import json
import os
import sys
import time
import urllib.request

STATS_URL = os.environ.get("STATS_URL", "http://127.0.0.1:9090/stats")
CHAOS_URL = os.environ.get("CHAOS_URL", "")       # e.g. http://10.43.0.53:8053/stats
SHOW_NAMES = "--names" in sys.argv

R, G, Y, D, B, X = "\033[31m", "\033[32m", "\033[33m", "\033[2m", "\033[1m", "\033[0m"


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return json.load(r)
    except Exception as e:  # noqa: BLE001
        return {"_error": str(e)}


def bar(ok, fail, width=20):
    total = ok + fail
    if total == 0:
        return D + "." * width + X
    n_ok = round(width * ok / total)
    return G + "#" * n_ok + R + "#" * (width - n_ok) + X


def render():
    s = get(STATS_URL)
    c = get(CHAOS_URL) if CHAOS_URL else {}
    out = ["\033[H\033[J"]
    out.append(f"{B}  WHAT HAPPENS WHEN DNS STOPS WORKING?{X}   {D}{time.strftime('%H:%M:%S')}{X}")
    if c and "_error" not in c:
        cfg = c["config"]
        rc = cfg["rcode"] or "-"
        drop = f"{cfg['drop'] * 100:.0f}%"
        delay = f"{cfg['delay_ms']} ms"
        col = Y if (cfg["drop"] or cfg["delay_ms"] or cfg["rcode"]) else G
        out.append(f"  dnschaos  drop {col}{drop}{X}   delay {col}{delay}{X}   rcode {col}{rc}{X}   "
                   f"| {c['qps_10s']} q/s | upstream: "
                   f"{(G if c['upstream_last'] == 'ok' else R)}{c['upstream_last']}{X}")
    elif CHAOS_URL:
        out.append(f"  dnschaos  {R}unreachable{X} {D}{c.get('_error', '')}{X}")
    out.append("  " + "-" * 96)
    out.append(f"  {B}{'VARIANT':<12}{'OK/s':>7}{'FAIL/s':>8}{'p50 ms':>9}{'p99 ms':>9}{'fail p50':>10}{'STUCK':>12}  {'HEALTH':<22}LAST ERROR{X}")
    if "_error" in s:
        out.append(f"  {R}loadgen stats unreachable: {s['_error']}{X}")
    else:
        for name, v in s.items():
            label = name.replace("frontend-", "")
            hanging = v["ok_per_s"] == 0 and v["fail_per_s"] == 0 and v.get("stuck", 0) > 0
            okc = G if v["fail_per_s"] == 0 and v["ok_per_s"] > 0 else (R if v["ok_per_s"] == 0 else Y)
            err = v["last_error"][:40]
            fp50 = f"{v['fail_p50_ms']}" if v["fail_per_s"] else "-"
            stuck = f"{v['stuck']} ({v['stuck_max_s']}s)" if v.get("stuck") else "-"
            health = (R + "hanging, no responses" + X) if hanging else bar(v["ok_per_s"], v["fail_per_s"])
            out.append(f"  {okc}{label:<12}{X}{v['ok_per_s']:>7}{v['fail_per_s']:>8}{v['p50_ms']:>9}{v['p99_ms']:>9}{fp50:>10}{stuck:>12}  "
                       f"{health:<22}  {D}{err}{X}")
    out.append("  " + "-" * 96)
    if SHOW_NAMES and c and "_error" not in c:
        out.append(f"  {B}DNS queries seen in the last 10s (what ndots:5 does to you){X}")
        for n, count in c["top_names_10s"]:
            out.append(f"    {count:>6}  {n}")
    out.append(f"  {D}naive=resolve+connect each call  pooled=keep-alive  cached=TTL 30s + stale-if-error  "
               f"resilient=3 retries, resolver timeout 1s  strict=readiness probe checks DNS{X}")
    sys.stdout.write("\n".join(out) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    try:
        while True:
            render()
            time.sleep(1)
    except KeyboardInterrupt:
        print()

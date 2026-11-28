#!/usr/bin/env python3
"""Steady load against every frontend variant; exposes rolling stats on :9090/stats.

Targets are resolved ONCE at startup (Service ClusterIPs are stable) so the load
generator itself is immune to the DNS chaos it is observing.
"""
import collections
import http.client
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGETS = [t.strip() for t in os.environ.get(
    "TARGETS", "frontend-naive,frontend-pooled,frontend-cached,frontend-resilient,frontend-strict").split(",")]
PORT = int(os.environ.get("TARGET_PORT", "8080"))
WORKERS = int(os.environ.get("WORKERS", "4"))
TIMEOUT = float(os.environ.get("TIMEOUT", "25"))
WINDOW = float(os.environ.get("WINDOW", "5"))
PAUSE = float(os.environ.get("PAUSE", "0.05"))

samples = {t: collections.deque() for t in TARGETS}   # (ts, ok, ms, err)
last_err = {t: ("", 0.0) for t in TARGETS}
inflight = {t: {} for t in TARGETS}                     # worker id -> start time of the request in progress
lock = threading.Lock()
ips = {}


def resolve_all():
    for t in TARGETS:
        while True:
            try:
                ips[t] = socket.getaddrinfo(t, None, socket.AF_INET)[0][4][0]
                print(f"[loadgen] {t} -> {ips[t]}", flush=True)
                break
            except OSError as e:
                print(f"[loadgen] cannot resolve {t} yet: {e}", flush=True)
                time.sleep(2)


def worker(target, wid):
    ip = ips[target]
    while True:
        t0 = time.time()
        with lock:
            inflight[target][wid] = t0
        ok, err = False, ""
        try:
            conn = http.client.HTTPConnection(ip, PORT, timeout=TIMEOUT)
            conn.request("GET", "/", headers={"Host": target})
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status == 200:
                ok = True
            else:
                try:
                    err = json.loads(body).get("error", f"HTTP {resp.status}")
                except Exception:  # noqa: BLE001
                    err = f"HTTP {resp.status}"
        except ConnectionRefusedError:
            err = "connection refused (no ready endpoints)"
        except (socket.timeout, TimeoutError):
            err = f"client timeout after {TIMEOUT:g}s"
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__
        ms = (time.time() - t0) * 1000
        with lock:
            inflight[target].pop(wid, None)
            samples[target].append((time.time(), ok, ms, err))
            if err:
                last_err[target] = (err, time.time())
        time.sleep(PAUSE)


def pct(sorted_vals, p):
    if not sorted_vals:
        return 0
    return sorted_vals[min(len(sorted_vals) - 1, int(p * len(sorted_vals)))]


def stats():
    now = time.time()
    out = {}
    with lock:
        for t in TARGETS:
            d = samples[t]
            while d and d[0][0] < now - WINDOW:
                d.popleft()
            oks = sorted(ms for _, ok, ms, _ in d if ok)
            fails = [ms for _, ok, ms, _ in d if not ok]
            err, at = last_err[t]
            stuck = [now - s for s in inflight[t].values() if now - s > 1.0]
            out[t] = {
                "ok_per_s": round(len(oks) / WINDOW, 1),
                "fail_per_s": round(len(fails) / WINDOW, 1),
                "p50_ms": round(pct(oks, 0.5)),
                "p99_ms": round(pct(oks, 0.99)),
                "fail_p50_ms": round(pct(sorted(fails), 0.5)),
                "stuck": len(stuck),                       # workers waiting > 1 s right now
                "stuck_max_s": round(max(stuck), 1) if stuck else 0,
                "last_error": err if err and now - at < 30 else "",
                "ip": ips.get(t),
            }
    return out


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(stats()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    resolve_all()
    for t in TARGETS:
        for i in range(WORKERS):
            threading.Thread(target=worker, args=(t, i), daemon=True).start()
    print(f"[loadgen] {WORKERS} workers x {len(TARGETS)} targets, stats on :9090", flush=True)
    ThreadingHTTPServer(("", 9090), Handler).serve_forever()

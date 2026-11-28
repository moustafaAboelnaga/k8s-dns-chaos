#!/usr/bin/env python3
"""Frontend that calls two backends by DNS name. MODE selects the resilience strategy.

MODE=naive      resolve + new TCP connection on every call, no retry   (what most code does)
MODE=pooled     one persistent keep-alive connection per backend, reconnect on error
MODE=cached     app-level DNS cache (TTL 30s) with stale-if-error, new connection per call
MODE=resilient  naive + 3 retries with backoff (pod also gets resolver timeout:1 attempts:1)
MODE=strict     naive, but the readiness probe (/ready) fails when DNS fails
"""
import http.client
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("MODE", "naive")
POD = os.environ.get("POD_NAME", socket.gethostname())
PORT = int(os.environ.get("PORT", "8080"))
HTTP_TIMEOUT = float(os.environ.get("HTTP_TIMEOUT", "3"))
RETRIES = int(os.environ.get("RETRIES", "3" if MODE == "resilient" else "1"))
CACHE_TTL = float(os.environ.get("CACHE_TTL", "30"))
BACKENDS = []
for item in os.environ.get("BACKENDS", "catalog:8080,cart:8080").split(","):
    host, _, port = item.strip().partition(":")
    BACKENDS.append((host, int(port or "8080")))

_cache = {}            # host -> (ip, expires_at)
_pool = {}             # host -> http.client.HTTPConnection
_locks = {host: threading.Lock() for host, _ in BACKENDS}
_cache_lock = threading.Lock()


def short_err(e):
    if isinstance(e, socket.gaierror):
        return "dns: " + (e.strerror or str(e))
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(e, ConnectionRefusedError):
        return "refused"
    if isinstance(e, ConnectionResetError):
        return "reset"
    if isinstance(e, http.client.RemoteDisconnected):
        return "disconnected"
    return type(e).__name__


def resolve(host):
    """Plain resolution: one getaddrinfo (A record only) - the resolver library decides timeouts."""
    return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]


_refreshing = set()


def _refresh(host):
    """Background refresh (single-flight). On failure the stale entry simply stays."""
    try:
        ip = resolve(host)
        with _cache_lock:
            _cache[host] = (ip, time.time() + CACHE_TTL)
    except OSError:
        pass
    finally:
        with _cache_lock:
            _refreshing.discard(host)


def resolve_cached(host):
    """Stale-while-revalidate + stale-if-error: never block a request on a lookup we already answered once.
    Safe here because a Service ClusterIP is stable for the life of the Service."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(host)
        if hit and hit[1] <= now and host not in _refreshing:
            _refreshing.add(host)
            threading.Thread(target=_refresh, args=(host,), daemon=True).start()
    if hit:
        return hit[0], "hit" if hit[1] > now else "stale"
    ip = resolve(host)              # first ever lookup: nothing to fall back on
    with _cache_lock:
        _cache[host] = (ip, now + CACHE_TTL)
    return ip, "miss"


def http_get(ip_or_host, port, host_header):
    conn = http.client.HTTPConnection(ip_or_host, port, timeout=HTTP_TIMEOUT)
    try:
        conn.request("GET", "/", headers={"Host": host_header})
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return json.loads(data)
    finally:
        conn.close()


def call_naive(host, port):
    t = time.time()
    ip = resolve(host)
    dns_ms = (time.time() - t) * 1000
    body = http_get(ip, port, host)
    body["dns_ms"] = round(dns_ms, 1)
    return body


def call_cached(host, port):
    t = time.time()
    ip, how = resolve_cached(host)
    dns_ms = (time.time() - t) * 1000
    body = http_get(ip, port, host)
    body["dns_ms"] = round(dns_ms, 1)
    body["cache"] = how
    return body


def call_pooled(host, port):
    with _locks[host]:
        for attempt in (1, 2):
            conn = _pool.get(host)
            fresh = False
            if conn is None:
                # a (re)connect is the only moment this strategy touches DNS
                conn = http.client.HTTPConnection(host, port, timeout=HTTP_TIMEOUT)
                _pool[host] = conn
                fresh = True
            try:
                conn.request("GET", "/")
                resp = conn.getresponse()
                data = resp.read()
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                body = json.loads(data)
                body["conn"] = "new" if fresh else "reused"
                return body
            except Exception:
                conn.close()
                _pool.pop(host, None)
                if attempt == 2:
                    raise


def call_resilient(host, port):
    last = None
    for attempt in range(RETRIES):
        try:
            body = call_naive(host, port)
            body["attempts"] = attempt + 1
            return body
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.1 * (2 ** attempt))
    raise last


CALL = {
    "naive": call_naive,
    "strict": call_naive,
    "pooled": call_pooled,
    "cached": call_cached,
    "resilient": call_resilient,
}[MODE]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/healthz"):
            return self._send(200, {"ok": True})
        if self.path.startswith("/ready"):
            if MODE == "strict":
                try:
                    resolve(BACKENDS[0][0])
                except OSError as e:
                    return self._send(503, {"ready": False, "error": short_err(e)})
            return self._send(200, {"ready": True})
        t0 = time.time()
        out = {"mode": MODE, "pod": POD}
        for host, port in BACKENDS:
            try:
                out[host] = CALL(host, port)
            except Exception as e:  # noqa: BLE001
                out["error"] = f"{host}: {short_err(e)}"
                out["ms"] = round((time.time() - t0) * 1000)
                return self._send(502, out)
        out["ms"] = round((time.time() - t0) * 1000)
        self._send(200, out)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"[frontend] mode={MODE} pod={POD} backends={BACKENDS} retries={RETRIES}", flush=True)
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()

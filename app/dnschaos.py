#!/usr/bin/env python3
"""dnschaos - a small DNS fault-injection proxy.

Sits between the pods and CoreDNS (pods point their resolv.conf at it) and can:
  * delay every answer      (slow DNS)
  * drop a fraction of them (flaky DNS, resolver timeouts)
  * answer SERVFAIL/NXDOMAIN (broken DNS)
Everything else is forwarded untouched to the real cluster DNS.

  python3 dnschaos.py                 run the proxy (UDP :5353, admin HTTP :8053)
  python3 dnschaos.py ctl set drop=0.3 delay_ms=2000 rcode=none
  python3 dnschaos.py ctl stats | config | reset
"""
import collections
import json
import os
import random
import socket
import struct
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "5353"))
ADMIN_PORT = int(os.environ.get("ADMIN_PORT", "8053"))
UPSTREAM = os.environ.get("UPSTREAM", "10.43.0.10")
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "53"))
UPSTREAM_TIMEOUT = float(os.environ.get("UPSTREAM_TIMEOUT", "3"))
ROTATE_S = float(os.environ.get("ROTATE_S", "5"))     # new upstream socket every N s (fresh NAT flow)
RCODES = {"servfail": 2, "nxdomain": 3, "refused": 5}

cfg = {"drop": 0.0, "delay_ms": 0, "rcode": None}
lock = threading.Lock()
stats = {
    "total": 0, "dropped": 0, "delayed": 0, "forwarded": 0, "injected": 0,
    "upstream_errors": 0, "upstream_last": "none yet", "started": time.time(),
}
names = collections.Counter()
expired_by_name = collections.Counter()   # which names never got an upstream answer
window = collections.deque()   # timestamps of recent queries, for q/s


def parse_question(data):
    i, labels = 12, []
    while i < len(data):
        n = data[i]
        if n == 0 or n & 0xC0:
            break
        labels.append(data[i + 1:i + 1 + n].decode("ascii", "replace"))
        i += 1 + n
    qtype = struct.unpack("!H", data[i + 1:i + 3])[0] if i + 3 <= len(data) else 0
    return ".".join(labels) or ".", qtype, i + 5  # end of question section


def error_response(data, rcode):
    _, _, qend = parse_question(data)
    hdr = bytearray(data[:12])
    flags = struct.unpack("!H", data[2:4])[0]
    flags = 0x8000 | (flags & 0x0100) | 0x0080 | rcode       # QR, RD copied, RA, RCODE
    struct.pack_into("!H", hdr, 2, flags)
    struct.pack_into("!HHHH", hdr, 4, 1, 0, 0, 0)
    return bytes(hdr) + data[12:qend]


class Upstream:
    """One long-lived UDP socket to the real DNS (rotated every ROTATE_S seconds so a dead
    NAT flow never sticks), with replies matched back to clients by a transaction id we assign.
    A socket per query looked simpler but lost ~1% of queries under load."""

    def __init__(self, listen_sock):
        self.listen_sock = listen_sock
        self.pending = {}          # our_id -> (client_addr, original query bytes, deadline)
        self.plock = threading.Lock()
        self.next_id = random.randint(0, 0xFFFF)
        self.sock = None
        self.rotate()
        threading.Thread(target=self.janitor, daemon=True).start()

    def rotate(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        s.connect((UPSTREAM, UPSTREAM_PORT))
        old, self.sock = self.sock, s
        threading.Thread(target=self.reader, args=(s,), daemon=True).start()
        if old:
            threading.Timer(UPSTREAM_TIMEOUT + 1, old.close).start()   # let late replies arrive first

    def send(self, data, addr):
        with self.plock:
            self.next_id = (self.next_id + 1) & 0xFFFF
            our_id = self.next_id
            self.pending[our_id] = (addr, data, time.time() + UPSTREAM_TIMEOUT)
        try:
            self.sock.send(struct.pack("!H", our_id) + data[2:])
        except OSError as e:
            with self.plock:
                self.pending.pop(our_id, None)
            with lock:
                stats["upstream_errors"] += 1
                stats["upstream_last"] = f"send error {e}"

    def reader(self, s):
        while True:
            try:
                resp = s.recv(4096)
            except ConnectionRefusedError:                 # ICMP port unreachable: no CoreDNS endpoints
                self.fail_all("REFUSED (no CoreDNS endpoints?)", rcode=2)
                continue
            except OSError:
                return                                     # socket rotated away and closed
            if len(resp) < 12:
                continue
            with self.plock:
                ent = self.pending.pop(struct.unpack("!H", resp[:2])[0], None)
            if ent is None:
                continue                                   # late or unknown reply
            addr, data, _ = ent
            with lock:
                stats["forwarded"] += 1
                stats["upstream_last"] = "ok"
            self.listen_sock.sendto(data[:2] + resp[2:], addr)

    def fail_all(self, why, rcode=None):
        with self.plock:
            ents = list(self.pending.values())
            self.pending.clear()
        with lock:
            stats["upstream_errors"] += len(ents)
            stats["upstream_last"] = why
        if rcode is not None:
            for addr, data, _ in ents:
                self.listen_sock.sendto(error_response(data, rcode), addr)

    def janitor(self):
        last_rotate = time.time()
        while True:
            time.sleep(0.25)
            now = time.time()
            with self.plock:
                expired = [k for k, v in self.pending.items() if v[2] < now]
                expired_names = [parse_question(self.pending[k][1])[0] for k in expired]
                for k in expired:
                    del self.pending[k]
            if expired:                                    # silence: the client will time out too
                with lock:
                    stats["upstream_errors"] += len(expired)
                    stats["upstream_last"] = "TIMEOUT"
                    for n in expired_names:
                        expired_by_name[n] += 1
            if now - last_rotate > ROTATE_S:
                last_rotate = now
                self.rotate()


def handle(up, sock, data, addr):
    qname, qtype, _ = parse_question(data)
    with lock:
        stats["total"] += 1
        names[f"{qname} ({'A' if qtype == 1 else 'AAAA' if qtype == 28 else qtype})"] += 1
        window.append(time.time())
        c = dict(cfg)
    if c["delay_ms"]:
        with lock:
            stats["delayed"] += 1
        time.sleep(c["delay_ms"] / 1000.0)
    if c["drop"] and random.random() < c["drop"]:
        with lock:
            stats["dropped"] += 1
        return                                           # silence: the client will time out
    if c["rcode"]:
        with lock:
            stats["injected"] += 1
        sock.sendto(error_response(data, RCODES[c["rcode"]]), addr)
        return
    up.send(data, addr)


def snapshot():
    now = time.time()
    with lock:
        while window and window[0] < now - 10:
            window.popleft()
        return {
            "config": dict(cfg),
            "qps_10s": round(len(window) / 10.0, 1),
            "top_names_10s": names.most_common(12),
            "upstream_timeouts_by_name": expired_by_name.most_common(8),
            **stats,
            "uptime_s": round(now - stats["started"]),
        }


class Admin(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj, indent=2).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if u.path == "/set":
            with lock:
                if "drop" in q:
                    cfg["drop"] = max(0.0, min(1.0, float(q["drop"])))
                if "delay_ms" in q:
                    cfg["delay_ms"] = max(0, int(float(q["delay_ms"])))
                if "rcode" in q:
                    cfg["rcode"] = q["rcode"].lower() if q["rcode"].lower() in RCODES else None
            print(f"[dnschaos] config -> {cfg}", flush=True)
            return self._json({"config": cfg})
        if u.path == "/reset":
            with lock:
                cfg.update(drop=0.0, delay_ms=0, rcode=None)
                names.clear()
            print("[dnschaos] reset", flush=True)
            return self._json({"config": cfg})
        if u.path == "/config":
            return self._json({"config": cfg})
        return self._json(snapshot())

    def log_message(self, *args):
        pass


def serve():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind(("", LISTEN_PORT))
    up = Upstream(sock)
    threading.Thread(target=lambda: ThreadingHTTPServer(("", ADMIN_PORT), Admin).serve_forever(), daemon=True).start()
    print(f"[dnschaos] udp :{LISTEN_PORT} -> {UPSTREAM}:{UPSTREAM_PORT}   admin http :{ADMIN_PORT}", flush=True)
    while True:
        data, addr = sock.recvfrom(4096)
        if len(data) < 12:
            continue
        threading.Thread(target=handle, args=(up, sock, data, addr), daemon=True).start()


def ctl(argv):
    base = f"http://127.0.0.1:{ADMIN_PORT}"
    cmd = argv[0] if argv else "stats"
    if cmd == "set":
        url = base + "/set?" + "&".join(argv[1:])
    elif cmd in ("reset", "config", "stats"):
        url = base + "/" + cmd
    else:
        sys.exit(__doc__)
    with urllib.request.urlopen(url, timeout=5) as r:
        print(r.read().decode())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "ctl":
        ctl(sys.argv[2:])
    else:
        serve()

#!/usr/bin/env python3
"""A deliberately boring backend (catalog / cart). Answers GET / with JSON."""
import json
import os
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SERVICE = os.environ.get("SERVICE_NAME", "backend")
POD = os.environ.get("POD_NAME", socket.gethostname())
PORT = int(os.environ.get("PORT", "8080"))
STARTED = time.time()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True   # headers and body are two writes; without this keep-alive clients pay ~100 ms of delayed-ACK

    def do_GET(self):
        if self.path.startswith("/healthz") or self.path.startswith("/ready"):
            body = b"ok"
            self.send_response(200)
        else:
            body = json.dumps({"service": SERVICE, "pod": POD, "uptime_s": round(time.time() - STARTED, 1)}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep logs quiet
        pass


if __name__ == "__main__":
    import signal
    import sys
    # As PID 1 in a container Python ignores SIGTERM by default; without this the old pods of a rollout
    # keep serving for the whole termination grace period and keep-alive clients never notice the rollout.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"[{SERVICE}] pod={POD} listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()

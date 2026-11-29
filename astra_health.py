"""Layer 7c: tiny web endpoint so free hosts see a running service, plus a self-ping to avoid idle sleep."""
import logging
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from astra_config import VERSION

log = logging.getLogger("astra")
STARTED = time.time()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("ok astra %s uptime %ds" % (VERSION, time.time() - STARTED)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def start_health_server(port):
    server = HTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health endpoint listening on port %s", port)
    return server


def start_self_ping(url, every=600):
    if not url:
        return

    def loop():
        while True:
            time.sleep(every)
            try:
                urllib.request.urlopen(url.rstrip("/") + "/healthz", timeout=20).read()
            except Exception as exc:
                log.warning("self-ping failed: %s", type(exc).__name__)

    threading.Thread(target=loop, daemon=True).start()
    log.info("Self-ping enabled every %ss", every)

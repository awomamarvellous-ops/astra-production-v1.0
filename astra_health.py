"""Layer 7c: a tiny web endpoint for the host and for UptimeRobot. It reports FAILURE when the main loop has gone quiet,
so a stuck Astra is restarted by the host and flagged by the monitor instead of looking 'up' while doing nothing."""
import logging
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

from astra_config import VERSION

log = logging.getLogger("astra")
STARTED = time.time()
STALL_AFTER = 600            # seconds the main loop may stay silent before the health check starts failing
_last_beat = time.time()


def beat():
    """Called after every complete pass of the main loop."""
    global _last_beat
    _last_beat = time.time()


def health_status(now=None):
    now = time.time() if now is None else now
    age = now - _last_beat
    if age > STALL_AFTER:
        return 503, "stalled: the main loop has been silent for %ds (astra %s)" % (age, VERSION)
    return 200, "ok astra %s uptime %ds loop %ds ago" % (VERSION, now - STARTED, age)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        code, text = health_status()
        body = text.encode()
        self.send_response(code)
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

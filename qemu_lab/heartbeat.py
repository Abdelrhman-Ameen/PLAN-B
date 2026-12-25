"""Guest heartbeat agent. Runs directly under Linux and uses only the standard library."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORTS = {"ramses": 9000, "backup": 9100}


class HeartbeatHandler(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        found = self.path == "/health"
        body = {"site_id": self.server.site_id} if found else {"error": "not found"}
        payload = json.dumps(body).encode("utf-8")
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass  # A probe every 2 seconds would fill the journal.


def create_server(site_id, address, port=None):
    if site_id not in PORTS:
        raise SystemExit(f"SITE_ID must be one of: {', '.join(PORTS)}")
    server = ThreadingHTTPServer((address, PORTS[site_id] if port is None else port), HeartbeatHandler)
    server.site_id = site_id
    return server


if __name__ == "__main__":
    with create_server(os.environ.get("SITE_ID"), os.environ["HEARTBEAT_ADDRESS"]) as heartbeat:
        heartbeat.serve_forever()

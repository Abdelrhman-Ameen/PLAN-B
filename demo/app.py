import json
import os
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def setting(name, default, choices):
    value = os.environ.get(name, default)
    if value not in choices:
        raise SystemExit(f"{name} must be one of: {', '.join(choices)}")
    return value


SERVICE_ID = setting("SERVICE_ID", "voice", ("voice", "internet", "sms", "ussd", "heartbeat"))
ROLE = setting("ROLE", "primary", ("primary", "backup"))
MODE = setting("DEMO_MODE", "normal", ("normal", "slow", "unavailable"))


class DemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"service_id": SERVICE_ID, "role": ROLE}
        status = HTTPStatus.OK

        if self.path not in ("/", "/health"):
            status = HTTPStatus.NOT_FOUND
            body["error"] = "not found"
        elif MODE == "unavailable":
            status = HTTPStatus.SERVICE_UNAVAILABLE
            body["error"] = "simulated outage"
        elif MODE == "slow":
            time.sleep(0.7)

        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8080), DemoHandler) as server:
        server.serve_forever()

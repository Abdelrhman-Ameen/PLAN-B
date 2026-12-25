"""HTTP checks for the lab services through their host ports."""
import http.client
import json
import urllib.error
import urllib.request

PRIMARY = {"voice": 9001, "internet": 9002, "sms": 9003, "ussd": 9004}
BACKUP = {"voice": 9101, "internet": 9102, "sms": 9103, "ussd": 9104}


def request(url, body=None, method="GET", timeout=1):
    """Return (status, JSON body). Status is None when there was no HTTP reply."""
    data = None if body is None else json.dumps(body).encode()
    message = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(message, timeout=timeout) as reply:
            status, payload = reply.status, reply.read()
    except urllib.error.HTTPError as exc:
        status, payload = exc.code, exc.read()
    except (OSError, http.client.HTTPException):
        return None, None
    try:
        return status, json.loads(payload) if payload else None
    except ValueError:
        return status, None


def serves(service, role):
    port = (PRIMARY if role == "primary" else BACKUP)[service]
    return all(request(f"http://127.0.0.1:{port}{path}") == (200, {"service_id": service, "role": role})
               for path in ("/health", "/"))

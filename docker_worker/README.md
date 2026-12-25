# Docker recovery worker

Install the project dependencies and build the local image if needed. Use `httpx` for the FastAPI tests.

```sh
python -m pip install fastapi uvicorn requests pyyaml pytest httpx
docker build -t planb/demo:v1 demo
python -m pytest -q tests/test_docker_worker.py
python -m docker_worker.api
```

## Local and guest deployment

Run one worker process on Backup Central so requests for the same service share a lock. The worker uses the guest's local Docker socket (Docker Desktop's named pipe on Windows). Build the image once before the drill. Recovery uses the cached tag with `--pull=never` and a 30-second startup deadline.

The default [inventory](services.yaml) works on a single host. Set `PLANB_INVENTORY` to a shared YAML file to override it. Only the four configured Docker services are eligible for recovery.

| Service | Host backup URL | CPU | RAM (MiB) |
| --- | --- | ---: | ---: |
| Voice | `http://127.0.0.1:9101` | 1 | 512 |
| Internet | `http://127.0.0.1:9102` | 1 | 1024 |
| SMS | `http://127.0.0.1:9103` | 1 | 256 |
| USSD | `http://127.0.0.1:9104` | 1 | 256 |

For the local fixture, the worker and backups listen on loopback. Free the selected backup port before testing. If the manual Voice demo is using 9101, stop it with `docker stop planb-voice-demo`.

For the VM lab, set `PLANB_GUEST_IP` to the backup guest's isolated interface address. For example, if the guest uses `192.168.50.2`, run this inside it:

```sh
PLANB_GUEST_IP=192.168.50.2 python -m docker_worker.api
```

Forward host loopback port 8101 to the guest worker on 8101. For each service, forward its host `backup_port` to the guest's `guest_port`, which defaults to the same number. The worker publishes and probes on the guest interface and returns the host loopback URL. For example, with `backup_port: 9103` and `guest_port: 19103`, the worker checks `http://192.168.50.2:19103/health` and `/` and returns `http://127.0.0.1:9103` for SMS. Keep ports distinct within each side.

## Recovery and release

Send the following JSON to `POST http://127.0.0.1:8101/recover` with `Content-Type: application/json`.

```json
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"voice"}
```

Expect `status: ready` and `backup_url: http://127.0.0.1:9101`. Check `/health` and `/` on the returned URL, then repeat the recover request and check that `docker ps --filter name=planb-voice-backup` shows one container. Send the same JSON to `POST http://127.0.0.1:8101/release` twice. Both releases should return HTTP 204 and the container should be gone.

To check isolation, send a second recovery request with a fresh incident UUID and `service_id: internet`. Release Voice using its original ID pair and verify that Internet still answers at `http://127.0.0.1:9102/health`. Release Internet with its own ID pair. A conflicting incident or mismatched resource limits prevents reuse.

## Local Ramses Compose and outage drills

From the repository root, build the image if it isn't cached, then start the three services and check their status.

```cmd
docker build -t planb/demo:v1 demo
docker compose up -d --wait
docker compose ps
```

The loopback health URLs are `http://127.0.0.1:9001/health` for Voice, `http://127.0.0.1:9002/health` for Internet, and `http://127.0.0.1:9000/health` for Heartbeat. Use `curl.exe -i` in Windows to check the HTTP status and service identity. Run the menu with `python -m docker_worker.manage`. When writing a Dockerfile through the menu, finish input with `END` and confirm the path. Builds use the selected Dockerfile's parent directory as their context.

Stop Voice and check that its health URL is unreachable while Internet and Heartbeat still return 200. Restore Voice, then repeat with Internet.

```cmd
docker compose stop voice
curl.exe -i http://127.0.0.1:9001/health
curl.exe -i http://127.0.0.1:9002/health
curl.exe -i http://127.0.0.1:9000/health
docker compose start voice
```

Stop just Heartbeat with `docker compose stop heartbeat`, check both primaries, then run `docker compose start heartbeat`. To try slow Voice health in Command Prompt, set `VOICE_DEMO_MODE=slow` before recreating Voice. Clear it afterward and recreate Voice again.

```cmd
set VOICE_DEMO_MODE=slow
docker compose up -d --wait voice
curl.exe -i -w "\nSeconds: %{time_total}\n" http://127.0.0.1:9001/health
set VOICE_DEMO_MODE=
docker compose up -d --wait voice
```

Use `docker compose down` to simulate a full Ramses outage. If the separate Voice backup from [the demo recipe](../demo/README.md) is running, its health URL on port 9101 should still return 200 while all three Ramses endpoints are down. Restore Ramses with `docker compose up -d --wait`.

With the separate backup running, run both the menu tests and the live Compose smoke test. The smoke test deliberately stops and restores Ramses. It leaves the three Ramses services running.

```cmd
python -m pytest -q tests/test_docker_manage.py
python -m pytest -q -s tests/compose_smoke.py
```

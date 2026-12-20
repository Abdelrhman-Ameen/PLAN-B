# Docker recovery worker

Install the project dependencies and build the local image if needed. Use `httpx` for the FastAPI tests.

```sh
python -m pip install fastapi uvicorn requests pyyaml pytest httpx
docker build -t planb/demo:v1 demo
python -m pytest -q tests/test_docker_worker.py
python -m docker_worker.api
```

The worker listens on loopback port 8101. Keep one worker process so requests for the same service share the same lock. The included inventory runs Voice on port 9101. To use the team's shared inventory, set `PLANB_INVENTORY` to its path before starting the worker. Startup uses the cached image and has a 30-second deadline.

Free port 9101 before starting a recovery. If the manual Voice demo from #2 is still running, stop it with `docker stop planb-voice-demo`.

Send the following JSON to `POST http://127.0.0.1:8101/recover` with `Content-Type: application/json`.

```json
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"voice"}
```

Expect `status: ready` and `backup_url: http://127.0.0.1:9101`. Check `/health` and `/` on the returned URL, then repeat the recover request and check that `docker ps --filter name=planb-voice-backup` shows one container. Send the same JSON to `POST http://127.0.0.1:8101/release` twice. Both releases should return HTTP 204 and the container should be gone.

## Ramses Compose and outage drills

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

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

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

Build the shared image before the drill. Start the four primaries and the local heartbeat fixture from the repository root.

```cmd
docker build -t planb/demo:v1 demo
docker compose --profile local up -d --wait
docker compose --profile local ps
```

The local profile publishes Voice, Internet, SMS and USSD on loopback ports 9001 through 9004 in that order. The local heartbeat fixture uses port 9000. Check `/health` and `/` for the expected `service_id` and `role: primary`. Run `python -m docker_worker.manage` to use the terminal menu. When writing a Dockerfile through the menu, finish input with `END` and confirm the path. Builds use the selected Dockerfile's parent directory as their context.

### Lab-only primary stop adapter

Start `python -m docker_worker.fault_adapter` in a second terminal. The adapter defaults to `127.0.0.1:8103`. After operator confirmation, send a POST with the service ID in the path. For example, to stop only Voice:

```cmd
curl.exe -i -X POST http://127.0.0.1:8103/lab/stop/voice
```

The adapter accepts `voice`, `internet`, `sms` and `ussd`. It checks the Compose project, service, image and primary identity before stopping the container. It returns HTTP 204 after confirming the container exited, including on a repeated stop. Unknown or missing primaries return 404, ambiguous or unrelated containers return 409, and Docker failures or unconfirmed stops return 503. Restore the service with `docker compose --profile local start voice`.

### Ramses VM deployment

On Ramses, prepare `planb/demo:v1` locally and use the isolated guest interface address assigned by the QEMU network. If the local fixture is already running on the same machine, remove it with `docker compose --profile local down` before switching profiles. For example, with guest address `192.168.50.1`:

```sh
export RAMSES_GUEST_IP=192.168.50.1
docker compose --profile vm up -d --wait
docker compose --profile vm ps
python -m docker_worker.fault_adapter
```

The VM profile starts only the four primaries. Run the Linux heartbeat agent separately. Forward host loopback ports 9001–9004 and 8103 to those ports on the guest interface. The heartbeat agent uses 9000 independently of Compose. On Backup Central, cache the same image and follow the worker deployment instructions above. The operator can restore a stopped primary from Ramses with `docker compose --profile vm start voice`.

### Local outage checks

Stop Voice and check that its health URL is unreachable while Internet and Heartbeat still return 200. Restore Voice, then repeat with Internet.

```cmd
docker compose --profile local stop voice
curl.exe -i http://127.0.0.1:9001/health
curl.exe -i http://127.0.0.1:9002/health
curl.exe -i http://127.0.0.1:9000/health
docker compose --profile local start voice
```

Stop just Heartbeat with `docker compose --profile local stop heartbeat`, check all four primaries, then run `docker compose --profile local start heartbeat`. To try slow Voice health in Command Prompt, set `VOICE_DEMO_MODE=slow` before recreating Voice. Clear it afterward and recreate Voice again.

```cmd
set VOICE_DEMO_MODE=slow
docker compose --profile local up -d --wait voice
curl.exe -i -w "\nSeconds: %{time_total}\n" http://127.0.0.1:9001/health
set VOICE_DEMO_MODE=
docker compose --profile local up -d --wait voice
```

Use `docker compose --profile local down` to simulate a full Ramses outage. If the separate Voice backup from [the demo recipe](../demo/README.md) is running, its health URL on port 9101 should still return 200 while all five local endpoints are down. Restore Ramses with `docker compose --profile local up -d --wait`.

With the separate backup running, run both the menu tests and the live Compose smoke test. The smoke test deliberately stops and restores Ramses. It leaves the four primaries and local heartbeat running.

```cmd
python -m pytest -q tests/test_docker_manage.py tests/test_fault_adapter.py
python -m pytest -q -s tests/compose_smoke.py
```

# Voice failover and return across two guests

The [recorded run](voice.jsonl) used the Docker track at `bf1401e`, Monitor and Gateway at `f757700`, Controller at `a787597` and QEMU at `2be5041`. Run the drill from a lab checkout that includes these components. The test stops Voice and restores it through the guest deployment tools.

## Prepare the lab

From the assembled checkout, install Python 3.11 or later and the dependencies in the project README. Follow the QEMU prerequisites in `qemu_lab/README.md`. Free ports 9000–9004 if the local Ramses Compose fixture is running.

For a new lab, fetch the Debian image and create both guests once.

```sh
python -m qemu_lab.lab fetch
python -m qemu_lab.lab create ramses backup
```

Start both guests and deploy the Docker track. The deployment builds the image in each guest, runs the four primaries and fault adapter on Ramses, and starts the worker on Backup Central. On a subsequent run, use `--skip-build` if the intended image is already cached on both guests.

```sh
python -m qemu_lab.lab start ramses backup
python -m qemu_lab.lab wait ramses backup
python -m qemu_lab.deploy ramses backup --ref bf1401e
python -m qemu_lab.lab status ramses backup
```

## Start Control on the host

Use separate terminals in the lab checkout. The recorded Windows run used port 8002 for the Monitor because 8001 was occupied. The shared HTTP clients avoid repeated setup time during probes. The Gateway uses the same Monitor address.

```cmd
python -m orchestrator.api
```

```cmd
python -c "import httpx, uvicorn; from monitor.api import create_app, load_config, INVENTORY_PATH, HealthClassifier, IncidentReporter; client=httpx.Client(trust_env=False); reporter=IncidentReporter(HealthClassifier(load_config(INVENTORY_PATH), client=client), controller_client=client); uvicorn.run(create_app(reporter, run_background_loop=True), host='127.0.0.1', port=8002)"
```

```cmd
python -c "import httpx, uvicorn; from dataclasses import replace; from gateway.api import create_app, load_gateway_config, INVENTORY_PATH, GatewayRouter; config=replace(load_gateway_config(INVENTORY_PATH), monitor_url='http://127.0.0.1:8002'); router=GatewayRouter(config, http_client=httpx.Client(trust_env=False)); uvicorn.run(create_app(router, run_background_loop=True), host='127.0.0.1', port=8080)"
```

## Run the drill

Keep the host processes running. With the test included in the assembled checkout, run:

```cmd
python -m tests.integration.docker_smoke --monitor-port 8002
```

For the separate worktrees used in the recorded run, run this from the lab checkout with the Docker checkout next to it in `PLAN-B`:

```cmd
python -c "import runpy; runpy.run_path('../PLAN-B/tests/integration/docker_smoke.py', run_name='__main__')" --monitor-port 8002
```

The drill writes a timestamped trace under `.lab/drills/`. It checks both heartbeats, all primaries, an empty queue and zero reservations before stopping Voice. Monitor creates the incident. The test verifies the backup through the same client URL and checks Internet, SMS and USSD throughout the drill. It restores Voice, waits for five healthy samples and sends the operator rearm request. After a timeout, 503 or 409, the script retries only if the same incident is still active and eligible. A reset that completes in the background passes once the incident and route are cleared, the client serves the verified primary, the backup is gone and capacity is free.

From the assembled checkout, run the rearm regression tests with `python -m pytest -q tests/integration/test_docker_smoke.py`.

With separate worktrees, run `python -m pytest -q ../PLAN-B/tests/integration/test_docker_smoke.py` from the lab checkout. These tests simulate HTTP responses and do not require running guests.

## Recorded result

On 26 December 2026, the Voice client at `http://127.0.0.1:8080/app/voice` served the backup and then the primary again. The first observed backup response came 24.838 seconds after the adapter confirmed the stop. This interval measures the time between the two observations. The other three services passed 204 checks with zero misses. The final reservation was 0 CPU and 0 MiB.

Earlier attempts encountered an adapter error, two worker recovery failures and a reset timeout. The failed attempts were cleaned up before retrying. The recorded run passed on the first rearm request.

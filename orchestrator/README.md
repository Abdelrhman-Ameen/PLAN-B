# Controller

From the repository root, install the local dependencies in your Python 3.11+ virtual environment.

```sh
python -m pip install pyyaml fastapi uvicorn httpx pytest
python -m pytest -q tests/orchestrator
```

In separate terminals, start the Controller and the fake Docker worker.

```sh
python -m orchestrator.api
python -m orchestrator.fake_worker
```

Send an incident from a third terminal and inspect its state.

```sh
curl -i -X POST http://127.0.0.1:8000/incidents \
  -H 'Content-Type: application/json' \
  -d '{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"voice"}'
curl -s http://127.0.0.1:8000/services/voice
```

The POST returns 202. Poll the service to observe `queued`, `starting` and `ready`. The scheduler waits five seconds from the first incident, then the fake worker waits two seconds before reporting readiness. The fake returns a fixture URL for the backup and does not serve traffic on that port. Run the Controller with one process so it has one queue and reservation table.

The API records all timestamps in UTC. Worker redirects, timeouts, invalid responses and explicit failures leave the service `failed` and retain its reservation until cleanup can be verified. State is in memory.

## Budget and reset

```sh
python -m orchestrator.cli status voice
python -m orchestrator.cli budget
python -m orchestrator.cli set-budget 2 2048
```

`GET /budget` returns `total`, `reserved` and `available` resource pairs plus an ordered `queue`. Queue entries include both IDs, runtime, priority, status and reason. Entries still collecting appear after eligible jobs, in arrival order until their batch closes.

After the gateway has verified traffic back on the primary, it sends the original incident payload to `POST /reset/voice`. The Controller checks the matching gateway route and both primary health and identity. A queued reset only cancels the pending incident. A recovery that was admitted requires a worker release response of 204. An unsuccessful release keeps the reservation and appears in the service's `error`. Resend the same incident to retry. Any repeated successful reset returns 204 without issuing a second release.

The fake worker above demonstrates dispatch only. The regression tests simulate gateway verification, primary endpoints and worker release. See the [shared API contract](../docs/operations.md#shared-contract).

## Ramses site outage drill

See the [site outage drill and evidence](../evidence/priority/README.md) for the scheduler fixture and the live two-guest procedure.

# Operations guide

## Three zones

| Zone | Runs here | Responsibility |
| --- | --- | --- |
| Host Control | Controller, Monitor, Gateway and Operations Dashboard | Detect, prioritize, dispatch, route and supervise the drill |
| VM 1 · Ramses Central | Linux heartbeat agent and Docker Compose primaries | Serve Internet, Voice, SMS and USSD |
| VM 2 · Backup Central | Linux heartbeat agent, Docker Engine, cached demo image and Docker Worker | Stay reachable and start backup containers on demand |

Both QEMU guests have independent writable disks and private networking. The host runs both guests and Control. Losing VM 1 simulates losing Ramses. Losing the physical host or its shared network is outside this lab. The HTTP stand-ins verify reachability and identity. Real telecom signaling, session continuity and subscriber data replication are outside the scope.

The operator boots the backup guest before the drill. Docker Engine stays inside each guest. The host calls a scoped recovery API in the backup guest and an allowlisted fault adapter in the Ramses guest. Keep credentials and VM disks outside Git.

## Detect

Probe each primary and each guest heartbeat independently every 2 seconds with a 1-second deadline. A connection failure, timeout, wrong service identity or non-200 response counts as a miss. A slow response that arrives before the deadline raises a warning and clears the consecutive miss count.

| Observation | Action |
| --- | --- |
| Three consecutive misses for one primary | Send one incident for that service per outage. Reuse its ID on retries. |
| Ramses heartbeat alone fails | Alert on heartbeat loss. Continue independent primary checks. |
| All primaries fail and Ramses heartbeat responds | Recover the affected services. Record that the heartbeat endpoint remains reachable. |
| All four primaries and Ramses heartbeat reach three misses | Emit one `SITE_UNREACHABLE` alert for the episode and process the separate service incidents. |
| Backup heartbeat fails | Warn that the backup guest may be unreachable. Check worker and per-service results independently. |

Each Linux heartbeat agent replies with a site identity independently of Docker. It is a diagnostic signal and has no recovery incident or reservation. A site alert describes reachability from Control.

## Prioritize

The first pending incident opens a 5-second window. Sort by ascending priority, then arrival order. Reserve CPU and RAM together before dispatch. If the job at the head cannot fit, keep it queued. Recheck pending work after a budget increase or confirmed release. Keep existing healthy backups running.

Start with 1 CPU and 1024 MiB. Voice gets the first slot. Raise the budget to 2 CPUs and 2048 MiB to start Internet, and then to 4 CPUs and 2048 MiB to admit SMS and USSD. These are workload caps, with room left for Linux, the worker and Docker. Provision the backup guest with at least 4 vCPUs and 3072 MiB for these demo settings. If the host cannot support these settings, document a smaller fixture and its expected order before the drill.

## Recover and return

1. Control validates the incident and replies with HTTP 202 before scheduling in the background. The Docker Worker looks up an allowed service in its inventory and uses the cached image. Retries reuse the matching instance or join startup. Keep one managed container per service.
2. The worker checks health and identity from inside the guest and returns the configured host-visible backup URL. Control validates the incident ID and URL. When startup times out without confirmed cleanup, retain the reservation.
3. The Gateway independently validates the address, health and identity of the backup before switching the service. Clients keep the same URL. Return HTTP 503 when neither route is usable.
4. After five consecutive healthy direct checks of a primary, the operator can approve return for that service. Verify traffic through the primary route. On failure, restore the healthy backup route and keep its reservation.
5. After verification, the Gateway requests Controller reset with the matching IDs. Control verifies the primary route and health, requests release and frees resources once release succeeds. Reject reset during startup, cancel queued work safely and retry failed cleanup with the same IDs.

## Shared contract

The Controller and Gateway use host loopback addresses. Configure QEMU to forward each host port to its guest, using listeners reachable on the isolated guest interface. Inside the backup guest, the worker probes the local published service port. Use separate per-service values for these two addresses even when the port numbers match. The Guest VM heartbeat must remain reachable with Docker stopped.

```yaml
batch_seconds: 5
budget: {cpu: 1, ram_mib: 1024}
workload_ceiling: {cpu: 4, ram_mib: 2048}
heartbeat_ports: {ramses: 9000, backup: 9100}
worker_url: "http://127.0.0.1:8101"
primary_fault_url: "http://127.0.0.1:8103"
services:
  voice:    {runtime: docker, priority: 1, cpu: 1, ram_mib: 512,  primary_port: 9001, backup_port: 9101, image: "planb/demo:v1"}
  internet: {runtime: docker, priority: 2, cpu: 1, ram_mib: 1024, primary_port: 9002, backup_port: 9102, image: "planb/demo:v1"}
  sms:      {runtime: docker, priority: 3, cpu: 1, ram_mib: 256,  primary_port: 9003, backup_port: 9103, image: "planb/demo:v1"}
  ussd:     {runtime: docker, priority: 4, cpu: 1, ram_mib: 256,  primary_port: 9004, backup_port: 9104, image: "planb/demo:v1"}
```

Host port mapping and API

| Host port | Target | Endpoint and response |
| --- | --- | --- |
| 9000 / 9100 | Ramses / Backup Linux agent | `GET /health` returns 200 with `site_id` of `ramses` or `backup` |
| 9001–9004 / 9101–9104 | Ramses / Backup containers | `GET /health` and `GET /` return 200 with `service_id` and `role` of `primary` or `backup` |
| 8103 | Ramses fault adapter | `POST /lab/stop/{service_id}` stops an allowlisted lab primary and returns 204 after confirmed stop. The operator confirms in the dashboard before sending the request. |
| 8101 | Backup Docker Worker | `POST /recover` returns a worker result. `POST /release` returns 204 after confirmed release. |
| 8001 | Host Monitor | `GET /alerts` returns active monitoring alerts for the dashboard. Each alert includes `code`, `site_id`, `service_id` (null for site alerts) and `observed_at`. |
| 8080 | Host Gateway | `GET /app/{service_id}` forwards the request. `POST /rearm/{service_id}` approves an eligible return. `GET /routes/{service_id}` returns both IDs, role and verified status. |
| 8000 | Host Controller | `POST /incidents` accepts an ID pair with 202. `GET /services/{service_id}` returns the IDs, status, backup URL and error. `GET /budget` and `PUT /budget` read or change totals. `POST /reset/{service_id}` accepts the matching ID pair. |

Incident, worker ready and worker failure examples

```jsonl
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"voice"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"ready","backup_url":"http://127.0.0.1:9101"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"failed","error":"health timeout"}
```

Controller service states are `primary`, `queued`, `starting`, `ready` and `failed`. The dashboard reads JSON through the API or fixture responses. Use a 30-second worker startup deadline and a longer Controller timeout.

## Rehearsal

1. Boot both guests. Start the Linux heartbeat agents, the Ramses primaries, the backup worker and host Control. Check all service identities and both guest heartbeats. Verify that no backup containers are running yet.
2. Stop Voice alone and test its recovery and return. Repeat with Internet, then check SMS and USSD independently. Stop Docker in Ramses once to demonstrate that its Linux heartbeat still responds.
3. Stop the Ramses VM. Capture four incidents and the site alert. Start with the default budget and use the two capacity increases to admit the waiting services. Verify all client URLs stay the same and both guest and service health are independently represented.
4. Restore Ramses. Approve and verify each return and confirm zero reservations after successful cleanup. Repeat with swapped priorities in a separate fixture.
5. Record fault, detection, enqueue, startup, route-switch and first client-response timestamps. Compare 5-second and 2-second batch windows over three trials per service and setting. Include failed runs and sampling uncertainty.

## Implementation history

The earlier single-host Docker demo and the standalone Voice worker are reusable baselines. They are on the `docker` track. The two-guest topology is the current lab target.

[Demo services](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/22) · [Voice worker](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/23) · [Compose and controls](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/24) · [Image tools](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/25)

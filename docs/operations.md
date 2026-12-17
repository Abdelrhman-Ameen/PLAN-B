# Ramses operations guide

[Architecture without names](../README.md#system-architecture) · [Team architecture](team.md#team-architecture) · [Decision rules](#detect) · [Shared contract](#shared-contract) · [Drill](#rehearsal) · [Team tasks](../README.md#task-order)

The July 2025 Ramses exchange fire disrupted fixed internet and mobile voice and data services. [Ahram Online’s account](https://english.ahram.org.eg/NewsContent/50/1201/549665/AlAhram-Weekly/Egypt/Recovering-from-the-Ramses-fire.aspx) also describes operations moving to other exchanges. The lab models that problem with independent **Voice** and **Internet** HTTP endpoints. The priorities, time limits and site layout below are experiment settings.

## Three zones

| Zone | Runs here | What happens when Ramses stops |
| --- | --- | --- |
| Ramses | Docker Compose project `ramses` with Voice, Internet and a heartbeat | The primary endpoints disappear. |
| Control | Health monitor, client gateway and priority controller | Probes and client requests continue. The controller decides what to start. |
| Recovery site | Docker Engine, cached Voice image, QEMU, prepared Internet guest disk and two workers | Workers launch the selected workloads on demand. No downloads are needed. |

The first lab uses one Linux machine and loopback ports. Control and the recovery workers run outside the Ramses Compose project. Stopping that project simulates losing access to the exchange. Losing the physical machine would also stop Control and recovery. Proving physical site resilience would require independent hosts and network paths.

Monitoring and traffic routing are working parts of the design. DNS and authentication can be added later as stand-ins. The first lab does not emulate telecom protocols, preserve a live call, migrate sessions or replicate subscriber data.

## Detect

Probe each Ramses `/health` endpoint directly every 2 seconds with a 1 second deadline. Run the checks independently. A connection failure, timeout or non-200 response counts as one miss per cycle. An on-time 200 clears the miss counter. Record latency and reason per target.

| Observation | Decision |
| --- | --- |
| Three consecutive successes taking at least 500 ms each | Warn about latency. Keep serving the primary. |
| One or two consecutive misses | Flag suspicion. Keep checking. |
| One service misses three times in a row | Mark that service down. Send one incident for it and leave healthy routes alone. |
| Heartbeat misses three times while a service responds | Alert on heartbeat loss. Recover only independently failed services. |
| Both services are down but heartbeat responds | Report two service outages. The site is still reachable. |
| Heartbeat and both services each reach three misses | Report `SITE_UNREACHABLE` once per episode. Keep the two service incidents. Never start a heartbeat backup. |

This is a diagnosis from Control's vantage point. A broken network path can produce the same observations as a power failure. Use a UUID per service outage and reuse it for retries. Keep checking the primary while a backup serves requests.

## Prioritize

The first pending incident opens a 5 second window. Lower priority numbers win within that batch. Break ties by arrival order. Reserve CPU and RAM atomically before dispatch. Keep the head queued if it cannot fit. Recheck on capacity changes or confirmed releases. Never interrupt a healthy running backup to make room.

Voice has first priority in this exercise. With 1 CPU and 1024 MiB available, only one backup fits. Raising the budget to 2 CPUs and 2048 MiB admits both. These are scheduling limits for backups. Leave extra host resources for Control, primary services and virtualization overhead.

## Recover and return

1. The controller acknowledges the incident immediately and dispatches a worker after scheduling. Workers allow one managed instance per service. A duplicate returns the existing result or joins its startup.
2. The worker verifies `/health` and the expected service identity at `/`. The controller checks the incident and configured destination. On ambiguous timeout, keep the reservation until confirmed cleanup.
3. The gateway polls controller state, independently verifies the expected local address, health and identity, and switches only that service. Keep the same client URL. Return HTTP 503 while neither target is usable. A new client request can succeed once the backup is ready.
4. **Failback requires operator approval.** After five consecutive healthy direct checks of the original service, accept a rearm request. A miss restarts the count. Check identity, switch the gateway back and verify a primary response through the client route. If verification fails, revert to a healthy backup and keep its reservation.
5. Only after that verification may the gateway request controller reset. The controller checks the matching incident, the verified route and primary health, then releases the owned instance. Reject reset during startup. Cancel queued work without launching it. Retry failed cleanup with the same ID and retain capacity until release succeeds. Rearm detection after reset succeeds.

## Shared contract

The Control track creates `services.yaml`. Other tracks can copy this fixture locally on day one. Keep the actual guest image outside Git.

```yaml
heartbeat_port: 9000
batch_seconds: 5
budget: {cpu: 1, ram_mib: 1024}
services:
  voice: {runtime: docker, priority: 1, cpu: 1, ram_mib: 512, primary_port: 9001, backup_port: 9101, image: "planb/demo:v1"}
  internet: {runtime: qemu, priority: 2, cpu: 1, ram_mib: 1024, primary_port: 9002, backup_port: 9102, disk_gib: 16, image: "internet-base.qcow2"}
```

Bind host ports to `127.0.0.1`. Choose a prepared base whose virtual size fits the disk. Start with worker deadlines of 30 seconds for Docker and 180 seconds for QEMU. Controller timeouts must exceed the corresponding worker deadline.

| Port | Request | Expected behavior |
| --- | --- | --- |
| 9000 | `GET /health` | Independent Ramses heartbeat |
| 9001, 9002, 9101, 9102 | `GET /health`, `GET /` | 200 when healthy. Root returns service ID and role, e.g. `{"service_id":"voice","role":"primary"}` or role `backup`. |
| 8080 | `GET /app/{service_id}` | Forward to the verified route for `voice` or `internet`. |
| 8080 | `POST /rearm/{service_id}`, `GET /routes/{service_id}` | Accept the ID pair below. Route status includes both IDs, `role` and `verified`. Retain the ID until reset succeeds. |
| 8000 | `POST /incidents` | Accept an ID pair with 202. Reject conflicting reuse or unknown services. |
| 8000 | `GET /services/{service_id}` | Return both IDs, `status`, `backup_url` and `error`. Use null for absent fields. States are `primary`, `queued`, `starting`, `ready`, `failed`. |
| 8000 | `GET /budget`, `PUT /budget` | Read totals, reservations and queue or set totals with `{"cpu":2,"ram_mib":2048}`. |
| 8000 | `POST /reset/{service_id}` | Accept the ID pair from the gateway after verified return. |
| 8101 Docker, 8102 QEMU | `POST /recover`, `POST /release` | Accept the same ID pair. Return a worker result on recovery or 204 after confirmed release. |

Example request, then two alternative worker responses

```jsonl
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"voice"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"ready","backup_url":"http://127.0.0.1:9101"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"failed","error":"health timeout"}
```

## Rehearsal

After implementation, start both workers, the controller, the Ramses Compose project and the monitor with its gateway. Sample both client URLs once per second and save the timestamp and response role.

1. Delay a service by 700 ms. Check the warning. Stop only the heartbeat and verify that healthy traffic stays on Ramses. Restore both settings.
2. Stop Voice alone, verify Docker recovery and complete failback. Repeat with Internet and QEMU.
3. Stop the whole Ramses project. Check for one site alert and two incidents. Verify Voice recovers first, raise capacity, then verify Internet. Restore both and follow the return steps. Repeat with reversed priorities.
4. Measure fault to detection, queue delay, startup, route change and first successful backup response. Compare 5 second and 2 second windows over three trials per runtime per setting. A shorter window may reduce delay but split related incidents across batches. Record failed trials and sampling uncertainty.

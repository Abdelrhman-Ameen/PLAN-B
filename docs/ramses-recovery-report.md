# PLAN B Ramses disaster recovery report

PLAN B models loss of a telecommunications exchange in a reproducible cloud computing lab. The experiment asks which services can recover first when backup CPU and RAM are limited, and when a client can get a valid response through the same URL. The Ramses Central fire motivated the scenario. The lab's selected priorities and recovery policies are part of the experiment. [Architecture and project scope](https://github.com/Abdelrhman-Ameen/PLAN-B/tree/63a23bc4a0f1b7eb2e924f2f965694d479988ea6#system-architecture)

## Topology and recovery path

Two QEMU Linux guests share a physical host. Ramses Central runs the Voice, Internet, SMS and USSD HTTP primaries in Docker Compose. Backup Central stays online with Docker Engine, the backup Worker and the cached image. Each guest has a Linux heartbeat agent independent of Docker. The host runs the Monitor, Controller and Gateway outside the guests. The Operations Dashboard reads alerts, service states, budgets and routes, and can send a confirmed request to stop a lab primary. [Operations](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/docs/operations.md) · [Dashboard](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/dashboard/README.md)

```mermaid
flowchart TB
    client[Client at the same service URL]
    subgraph host[One physical host]
        gateway[Gateway]
        monitor[Monitor]
        controller[Controller]
        subgraph ramses[VM 1 · Ramses Central]
            primary[Docker Compose primaries]
            heartbeat1[Linux heartbeat]
        end
        subgraph backup[VM 2 · Backup Central]
            worker[Docker recovery Worker]
            replacements[Backup containers]
            heartbeat2[Linux heartbeat]
        end
    end
    client --> gateway
    gateway -->|Normal route| primary
    gateway -->|Verified alternate route| replacements
    monitor -.->|Health probes| primary
    monitor -.-> heartbeat1
    monitor -.-> heartbeat2
    monitor -->|Service incident| controller
    controller -->|Start or release| worker
    worker --> replacements
    gateway -->|Approved return and reset| controller
```

The Monitor checks each primary and both heartbeats. Consecutive misses cause separate service incidents. Simultaneous loss of reachability to all primaries and the Ramses heartbeat also produces a site alert. The Controller uses the batch window to collect incidents, then reserves CPU and RAM in priority order. The Worker starts the selected container and checks its identity. The Gateway independently verifies the backup before serving the same client URL from it. During the interval with no usable route, the Gateway can return HTTP 503. [Shared contract and alert rules](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/docs/operations.md#shared-contract)

Failback is per service. After the Monitor records five consecutive healthy primary checks, the operator can approve return. The Gateway verifies the primary and sends the matching incident to Controller reset. The Controller releases the backup and frees the reservation after cleanup is confirmed. A restart of the in-memory Controller requires reconciling existing backups and routes before restarting recovery. [Return sequence](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/docs/operations.md#recover-and-return) · [Controller restart evidence](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/faults/results.md#controller-restart)

## Full Ramses VM outage

Powering off the Ramses guest produced **one site alert and four distinct incidents**. After each capacity increase, the trial verified which services returned valid responses from the Backup guest. The recorded priorities were Voice, Internet, SMS and USSD, in that order. [Configured service priorities](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/services.yaml) · [Raw full-outage trace](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/priority/ramses-full-outage.jsonl)

| Backup workload cap | Newly verified through the Gateway | Total reserved after the stage |
| --- | --- | --- |
| 1 CPU / 1024 MiB | Voice | 1 CPU / 512 MiB |
| 2 CPUs / 2048 MiB | Internet | 2 CPUs / 1536 MiB |
| 4 CPUs / 2048 MiB | SMS and USSD | 4 CPUs / 2048 MiB |

The three rows come from the [`budget_stage_verified` events in the full-outage trace](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/priority/ramses-full-outage.jsonl#L5-L9).

All four approved returns verified the primary on the same client URL on the first approval attempt. Docker reported one backup container creation per incident. The final reservation was **0 CPU / 0 MiB**, the queue was empty, and no backup containers remained. This run measured admission and failback checkpoints. The separate timing experiment measures elapsed client recovery from the fault request. [Return, Docker event and final budget records](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/priority/ramses-full-outage.jsonl#L11-L21)

## Client interruption and batch window comparison

The timing campaign uses the same Gateway URL during a single-service fault. It measures the interval from the fault request to the first valid response identifying the backup, and separately records the stop acknowledgement, detection, queueing, Worker readiness and verified Gateway route. The experiment overrides the batch window only in a temporary inventory, so the existing default remains in place. See the [timing method and results](../evidence/timing/README.md) and [raw client and phase events](../evidence/timing/recovery-timing.jsonl).

| Workload | Median fault request to first valid backup, 5 s then 2 s | Median observed client interruption, 5 s then 2 s |
| --- | --- | --- |
| Voice | 13.12 s → 10.12 s | 10.77 s → 7.77 s |
| Internet | 13.12 s → 10.12 s | 10.77 s → 7.77 s |

All 12 trials passed, including three repetitions for each service and window. The largest observed gap between the last unavailable probe and the first valid backup response was 0.31 s. The medians describe this single-host KVM experiment. The campaign uses single-service incidents and does not measure how shortening the window changes priority behavior during a simultaneous site outage. [Campaign results and polling caveat](../evidence/timing/README.md#recorded-result)

## Failure evidence and limits

| Scenario | Observed behavior |
| --- | --- |
| Earlier live Internet failback race | Background Gateway sync could overwrite a verified return. The Controller rejected the reset with HTTP 409. The subsequent Gateway change rechecks the route before writing and increases the reset timeout. [QEMU evidence](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/559b2917a123ad21f44ac5766f6ac5ec87302f72/docs/internet-recovery.md#results) · [Gateway fix](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/44) |
| Missing backup image or Monitor stopped after startup | The Internet rehearsal recorded failures and restored the primary. It used the saved incident ID for cleanup when the Monitor was gone. [Automatic Internet drill results](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/559b2917a123ad21f44ac5766f6ac5ec87302f72/docs/internet-recovery.md#results) |
| Repeated incident, lost response or failed release | The Controller fixtures checked duplicate delivery, mismatched IDs, invalid Worker replies, response loss and release retries. The report records **48 passing Controller tests, including 8 fault cases**. [Controller fault results](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/faults/results.md) |

The workloads return identifying HTTP responses. These experiments do not model real voice sessions, telecom signaling, subscriber-data replication or a production workload. A passing readiness check verifies the expected endpoint and identity at the sampled time. It does not establish throughput under load or continuity of existing sessions. Both guests share one physical host and network. The test shows guest-level recovery, while failure of the physical host can remove both guests and their Control processes. Client timings depend on the host, emulator, startup time and request sampling. [Lab scope](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/docs/operations.md#three-zones) · [Sampling and campaign scope](../evidence/timing/README.md)

## Reproduce the results

| Evidence | Command and executable revisions |
| --- | --- |
| Client timing | Run `python benchmarks/recovery_timing.py` with the dedicated QEMU checkout, lab directory, output path and pinned refs in the [campaign guide](../evidence/timing/README.md). The first row of the [JSONL](../evidence/timing/recovery-timing.jsonl) records the exact tested components. |
| Full outage | Run `python -m orchestrator.site_outage_drill` with `--qemu-root`, `--lab-dir`, `--power-cut-ramses`, and a fresh `--trace` path. The live run used drill/Controller `4992270`, QEMU `559b291`, Monitor/Gateway `51e439d` and Docker `bf1401e`, with environment details in the [full-outage guide](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/priority/README.md#completion-evidence-for-16). |
| Controller fault fixtures | Run `python -m pytest -q tests/orchestrator` on the Controller branch. The [fault report](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/c29b3835a9f7f181e444ba2f1f2957efa701b432/evidence/faults/results.md) records its tested revision and results. |
| Dashboard checks | Run `python -m pytest -q tests/dashboard` on [Dashboard merge `63a23bc`](https://github.com/Abdelrhman-Ameen/PLAN-B/tree/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/dashboard). Run `python -m dashboard.api --fixture` for the standalone dashboard. The [dashboard guide](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/63a23bc4a0f1b7eb2e924f2f965694d479988ea6/dashboard/README.md) describes the live smoke check. |

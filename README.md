# PLAN B

**Stop a primary service. Keep the same client URL.** PLAN B detects the outage, starts a Docker container or a QEMU virtual machine and switches traffic after the backup passes its health check.

This is the starting plan for a four-person cloud computing lab. The application is still to be built.

[Start here](#start-here) · [Task order](#task-order) · [Integration map](#integration-map) · [Shared contract](#shared-contract) · [All issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues) · [Milestones](https://github.com/Abdelrhman-Ameen/PLAN-B/milestones)

## Start here

Use Git, GitHub CLI and Python 3.11+ on a Linux lab machine. Each teammate needs repository access. Sign in with `gh auth login` if needed.

```sh
gh repo clone Abdelrhman-Ameen/PLAN-B
cd PLAN-B
python3 -m venv .venv
source .venv/bin/activate
python -m pip install fastapi uvicorn requests pyyaml pytest
```

Choose **one row**. Switch to your branch and create your folder as part of your first task. The folders and servers below are planned work.

| Person | Branch command | Start with | First proof |
| --- | --- | --- | --- |
| 1 | `git switch monitor` | [#1 · monitor](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) in `monitor/` | Two misses are harmless. Three mark a service down. |
| 2 | `git switch docker` | [#2 · docker](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) in `docker_worker/` | A tagged image answers a request. |
| 3 | `git switch qemu` | [#3 · qemu](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) in `qemu_worker/` | A guest answers through a forwarded port. |
| 4 | `git switch orchestrator` | [#4 · orchestrator](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) in `orchestrator/` | Two incidents compete for one slot. |

People 1 and 4 can start with Python alone. Person 2 needs Docker and the Compose plugin. Person 3 needs QEMU, `qemu-img` and a Linux guest image. Use a separate lab directory outside Git for images and disks.

**For each issue**, run your tests, push your branch with `git push` and open a pull request into `main` with `Closes #N` and the results. Ask a teammate to review. Keep the branch after merge. Before your next task, run `git fetch origin` and `git merge origin/main` on your branch.

## Task order

Open your role and follow the rows. **Needs** lists only other people's outputs. A dash means you can use your own work and local test doubles. GitHub tracks these handoffs as native issue dependencies. Each role has five issues and 18 relative effort points.

<details>
<summary><strong>Person 1 · monitor</strong> — Detection and traffic switching</summary>

Probe the primary directly so routing a client to a backup never hides the outage. [Open tasks](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22Person%201%22%20sort%3Acreated-asc)

| Stage | Issue | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [S1](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#1 Detect an outage without false alarms](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) | — | Per-service health and a three-miss threshold | 3 |
| [S2](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#5 Deliver one incident per outage](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) | — | Retry-safe incident delivery | 4 |
| [S3](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#9 Keep client requests on one stable URL](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) | — | Stable client routing and controlled return | 5 |
| [S4](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#15 Measure client downtime on both recovery paths](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/15) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Measured recovery and availability evidence | 3 |
| [S5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#17 Publish the design and testing report](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/17) | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | Design and testing report | 3 |

</details>

<details>
<summary><strong>Person 2 · docker</strong> — Docker recovery and demo services</summary>

After [#10](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10), work on [#18](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) while waiting for the live Docker test. [Open tasks](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22Person%202%22%20sort%3Acreated-asc)

| Stage | Issue | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [S1](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#2 Build and run a tagged backup image](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) | — | Reusable image and a manual smoke test | 4 |
| [S2](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#6 Start a healthy Docker backup on request](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/6) | — | A health-gated Docker worker | 4 |
| [S3](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#10 Run two primaries with Compose and inspect containers](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10) | — | Two controllable primaries and Docker controls | 4 |
| [S4](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#13 Prove automatic Docker failover](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13) | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) | End-to-end Docker trace | 3 |
| [S5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#18 Search, pull and verify Docker images](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) | — | Docker image management and usage guide | 3 |

</details>

<details>
<summary><strong>Person 3 · qemu</strong> — VM provisioning and recovery</summary>

Prove guest networking early. A running QEMU process alone cannot show readiness. [Open tasks](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22Person%203%22%20sort%3Acreated-asc)

| Stage | Issue | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [S1](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#3 Boot a QEMU backup from a clean disk](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) | — | Reproducible VM boot and host access | 5 |
| [S2](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#7 Automate VM startup and readiness](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/7) | — | A health-gated QEMU worker | 4 |
| [S3](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#11 Create a VM from prompts or a configuration file](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/11) | — | Validated VM configuration and controls | 3 |
| [S4](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#14 Prove automatic QEMU failover](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9), [#10](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10) | End-to-end VM trace | 3 |
| [S5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#19 Rehearse a clean installation and assemble the user manual](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/19) | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#18](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) | Rehearsed user manual | 3 |

</details>

<details>
<summary><strong>Person 4 · orchestrator</strong> — Priority and capacity control</summary>

After [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12), run [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) against fakes while the two runtime tests finish. [Open tasks](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22Person%204%22%20sort%3Acreated-asc)

| Stage | Issue | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [S1](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#4 Choose the next backup under a fixed budget](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | — | Validated inventory and a priority queue | 4 |
| [S2](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#8 Dispatch incidents and publish recovery state](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8) | — | Nonblocking dispatch and status API | 5 |
| [S3](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#12 Adjust capacity and reset a recovered service](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) | — | Live budget and safe reset | 3 |
| [S4](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#16 Demonstrate priority across both runtimes](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Mixed outage and priority evidence | 4 |
| [S5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#20 Test bad responses and exhausted capacity](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | — | Fault handling regression suite | 2 |

</details>

## Integration map

Build each component against a local substitute first. The two real recovery tests can run on separate machines or in separate clean runs on one machine.

```mermaid
flowchart TD
    subgraph early["Stages 1–3 · Start together"]
        A["1 · Probes #1 → Alerts #5 → Gateway #9"]
        B["2 · Image #2 → Worker #6 → Compose #10"]
        C["3 · Guest #3 → Worker #7 → VM controls #11"]
        D["4 · Queue #4 → API #8"]
        D --> E["Budget and reset #12"]
    end
    A --> F["Docker outage #13"]
    A --> G["QEMU outage #14"]
    B --> F
    B -->|Primaries| G
    C --> G
    D --> F
    D --> G
    F --> H["Measure both #15"]
    G --> H
    F --> I["Mixed priority #16"]
    G --> I
    E --> I
    E --> J["Fault tests #20"]
    B --> K["Image tools #18"]
    H --> L["Report #17"]
    I --> L
    J --> L
    I --> M["Manual #19"]
    K --> M
```

| Stage | Exit test |
| --- | --- |
| 1 · Prove each component | Four independent demonstrations work locally. |
| 2 · Automate recovery | Each process passes its own tests with fake peers. |
| 3 · Prepare the lab | Two primaries, one client address per service, VM controls and an adjustable budget are ready. |
| 4 · Connect and measure | Both runtimes recover separately. Under contention, priority decides who waits. |
| 5 · Verify and submit | Commit documented source, user manual, report, test cases and measured evidence. |

## Shared contract

**One Linux host for the first demo.** Docker Compose runs two stateless primaries and a separate server heartbeat. Run the monitor with its gateway, the orchestrator and the two workers as separate Python processes on the host. Bind all ports to `127.0.0.1`. Only the workers launch backups. Add services as inventory rows and keep the worker interface the same.

<details>
<summary><strong>Day-one fixtures</strong> · inventory, ports and example messages</summary>

Person 4 owns `services.yaml`. Everyone else can copy these values into a local test fixture before that file exists. Keep test fixtures in your own test folder.

```yaml
heartbeat_port: 9000
budget: {cpu: 1, ram_mib: 1024}
services:
  catalog: {runtime: docker, priority: 1, cpu: 1, ram_mib: 512, primary_port: 9001, backup_port: 9101, image: "planb/demo:v1"}
  reports: {runtime: qemu, priority: 2, cpu: 1, ram_mib: 1024, primary_port: 9002, backup_port: 9102, disk_gib: 16, image: "reports-base.qcow2"}
```

Resolve the guest filename inside a local image directory. Choose a prepared base that fits 16 GiB or update the example size together. The scheduler accounts for backup CPU and memory. Check host headroom and disk space separately.

| Endpoint | Behavior |
| --- | --- |
| Primary or backup `GET /health` and `GET /` | Health returns 200 when usable. Root returns e.g. `{"service_id":"catalog","role":"primary"}` or the same ID with role `backup`. |
| Gateway `8080 GET /app/catalog` or `/app/reports` | Forward to the selected healthy target. Return 503 during a gap. |
| Controller `8000 POST /incidents` | Accept the ID pair below with HTTP 202. Reuse the same ID on retry. |
| Worker `8101` Docker or `8102` QEMU, `POST /recover` | Receive the same pair. Return a ready or failed result. Read resource settings from the inventory. |
| Controller `GET /services/{service_id}` | Return service ID, incident ID, status and backup URL or error. Use null for absent fields. States are `primary`, `queued`, `starting`, `ready`, `failed`. |
| Controller `GET /budget` and `PUT /budget` | Inspect capacity or set totals with `{"cpu":2,"ram_mib":2048}`. |
| Worker `POST /release` | Accept the ID pair. Verify the owned resource is gone before returning 204. |

The first line is the common request. The next two lines are alternative worker responses.

```jsonl
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","service_id":"catalog"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"ready","backup_url":"http://127.0.0.1:9101"}
{"incident_id":"cfa506f7-3473-4131-9b59-8387a40860c6","status":"failed","error":"health timeout"}
```

</details>

<details>
<summary><strong>Outage drill</strong> · detection, scheduling, routing and reset</summary>

1. Request both stable URLs. Verify both return the primary role. Stop the Compose group together to simulate losing a server.
2. Probe the server heartbeat and each primary directly every 2 seconds with a 1 second timeout. A missed heartbeat alone never moves healthy traffic. Three consecutive misses create one incident per service. Retry delivery with the original ID.
3. The first pending event opens a 5 second collection window. Lowest priority number wins within the batch, then earliest arrival. Reserve CPU and RAM before dispatch. Keep the head queued if it cannot fit. Running backups stay in place.
4. Catalog starts first. The gateway verifies the incident, allowed URL, health and identity before switching. Reports waits. Increase the budget to 2 CPUs and 2048 MiB. Verify both client URLs return the backup role.
5. Restart the Compose group. For each service call gateway `POST /rearm/{service_id}` with the ID pair. Verify primary health and identity, switch back, then call controller `POST /reset/{service_id}` with the same pair. The controller checks primary health, releases the worker and clears reservations. The gateway rearms detection only after success. Keep failed cleanup visible and retry with the same ID.

**Scope.** This lab measures service recovery on a surviving host. It does not protect against loss of that host, restore persistent data or replicate controller memory. A second recovery host and durable incident storage are future extensions. Keep the demo local and use only disposable workloads.

</details>

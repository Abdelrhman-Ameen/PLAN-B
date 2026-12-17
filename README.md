# PLAN B · Ramses exchange recovery

**Detect → Prioritize → Recover.** If Ramses goes offline and the alternate exchange can restore only one service, which one should come back first?

This university lab models Voice and Internet with two HTTP services. Clients keep one URL per service. The team will measure the interruption, verify recovery and switch traffic back to Ramses after it stabilizes. **Status** · Design and tasks ready. Implementation starts with the four first issues below.

[System architecture](#system-architecture) · [Recovery sequence](#recovery-sequence) · [Team roles](docs/team.md) · [Start here](#start-here) · [Task order](#task-order) · [Integration map](#integration-map)

## System architecture

[Download editable diagram](docs/architecture.drawio) · [With team names](docs/team.md) · [Operations guide](docs/operations.md) · [Dashboard data flow](#dashboard-data-flow)

To move boxes and reconnect arrows, download the `architecture.drawio` file and open it in [diagrams.net](https://app.diagrams.net/) using **File → Open From → Device**. The GitHub preview below uses Mermaid.

```mermaid
---
config:
  htmlLabels: false
  flowchart:
    htmlLabels: false
    nodeSpacing: 36
    rankSpacing: 40
    subGraphTitleMargin:
      bottom: 10
---
flowchart TD
    user(["Client URL"]) --> gateway["Gateway<br/>Port 8080"]
    subgraph site["Ramses · Compose"]
        voice["Voice<br/>Port 9001"]
        beat["Heartbeat<br/>Port 9000"]
        internet["Internet<br/>Port 9002"]
    end
    gateway -->|Normal| voice
    gateway ~~~ beat
    gateway -->|Normal| internet
    voice -.-> probe
    beat -.-> probe
    internet -.-> probe
    subgraph ctrl[" "]
        probe["Control<br/>Health checks<br/>Poll every 2 s<br/>Timeout 1 s"]
        probe -->|3 misses| incident["One incident<br/>per service"]
        probe -.->|Slow response| warn["Alert only"]
        incident --> queue["Controller<br/>Port 8000<br/>5 s batch<br/>Voice first"]
        queue -.->|Status| dashboard["Dashboard<br/>Streamlit<br/>Port 8501"]
        queue --> budget["Reserve CPU<br/>and RAM<br/>Wait if full"]
    end
    subgraph rec["Recovery site"]
        docker["Docker worker<br/>Port 8101"]
        vm["QEMU worker<br/>Port 8102"]
        docker --> container["Voice<br/>Container<br/>Port 9101"]
        vm --> guest["Internet<br/>Guest VM<br/>Port 9102"]
        container --> check{"Healthy?<br/>Correct ID?"}
        guest --> check
    end
    budget -->|Voice| docker
    budget -->|Internet| vm
    check -->|No| failed["Report error<br/>Keep route"]
    check -->|Yes| change["Verify backup<br/>Switch traffic<br/>Keep URL"]
    change -->|5 healthy checks| approve["Operator<br/>approval"]
    approve -->|Approved| back["Route back<br/>to Ramses<br/>Verify traffic"]
    back -->|Verified| release["Release<br/>backup"]
    classDef normal fill:#eaf1ff,stroke:#4776bc,color:#142f56
    classDef control fill:#fff3db,stroke:#bd7616,color:#693707
    classDef recovery fill:#dff6ee,stroke:#2c8874,color:#104d42
    classDef error fill:#ffeded,stroke:#ce7575,color:#74292b
    class voice,internet,beat,back,release normal
    class probe,incident,queue,budget,gateway,approve control
    class docker,vm,container,guest,check,change recovery
    class warn,failed error
    class dashboard normal
    style site fill:transparent,stroke:#91aed7
    style ctrl fill:transparent,stroke:#d8ae6e
    style rec fill:transparent,stroke:#77b7a7
```

Dashed lines show status updates. Three misses on **all three** Ramses endpoints mean the site is unreachable from Control. A heartbeat failure alone raises an alert. Each failed service gets one incident per outage.

**Ramses** runs the primary services in Docker Compose. **Control** checks health, schedules recovery and directs traffic. **The recovery site** starts Voice in Docker and Internet in QEMU. The first drill uses three logical zones on one Linux host and simulates site loss by stopping only Ramses.

[How we detect an outage](docs/operations.md#detect) · [Who recovers first](docs/operations.md#prioritize) · [How we return](docs/operations.md#recover-and-return) · [Shared API and ports](docs/operations.md#shared-contract)

## Recovery sequence

With one CPU available, Voice starts first. Internet waits until the operator adds capacity. The gateway verifies each backup before switching traffic. The controller releases the backup only after the gateway confirms that Ramses is serving requests again.

![UML sequence showing outage detection, priority-based recovery and the operator-approved return to Ramses](docs/sequence.png)

[Open full-size diagram](docs/sequence.png) · [Editable PlantUML source](docs/sequence.puml)

To edit the diagram in Visual Paradigm Online, choose **More → Lab → Insert PlantUML** and paste the source. After editing, update both the source and the PNG preview.

## Dashboard data flow

```mermaid
---
config:
  sequence:
    mirrorActors: false
    actorMargin: 95
    height: 48
    messageMargin: 38
---
sequenceDiagram
    participant D as Dashboard
    participant B as PLAN B backend
    D->>B: Stop container
    B-->>D: JSON status updates
```

Select **Voice** or **Internet** to request a stop at Ramses. The dashboard displays the JSON updates as the backend detects the outage and recovers the service.

[Editable diagram](docs/dashboard.drawio) · [Dashboard task #21](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21)

## Start here

Use Linux, Git, GitHub CLI and Python 3.11+. Sign in with `gh auth login` using an account with repository access.

```sh
gh repo clone Abdelrhman-Ameen/PLAN-B
cd PLAN-B
python3 -m venv .venv
source .venv/bin/activate
python -m pip install fastapi uvicorn requests pyyaml pytest
```

Pick one track. Switch branches, open task 1 and create your folder. Use the [example inventory and messages](docs/operations.md#shared-contract) as local fixtures until the other tracks are ready.

| First issue | Branch | Folder | First result |
| --- | --- | --- | --- |
| [Monitor 1/6 · #1](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) | `git switch monitor` | `monitor/` | Detect a simulated outage |
| [Docker 1/5 · #2](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) | `git switch docker` | `docker_worker/` | Run the Voice image |
| [QEMU 1/5 · #3](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) | `git switch qemu` | `qemu_worker/` | Reach a guest from the host |
| [Control 1/5 · #4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | `git switch orchestrator` | `orchestrator/` | Choose between two incidents |

Monitor and Control can start with Python alone. Docker needs Docker Engine and the Compose plugin. QEMU needs QEMU, `qemu-img` and a Linux guest image. Keep guest images and credentials outside Git.

For each task, test your changes, commit and push to your branch. Open a pull request into `main` with the test results and `Closes #N` using the GitHub issue number. Ask a teammate to review. Keep your branch after merge. Before the next task, run `git fetch origin` and `git merge origin/main` on your branch.

## Task order

Each track has five core tasks worth 18 estimated points. Monitor has one additional 2-point dashboard task. The number after **#** is the permanent GitHub issue number. **Needs** lists only required inputs from other tracks. A dash means you can proceed with your own work or test doubles. The [team diagram](docs/team.md) shows who works on each track. GitHub assignees are managed separately.

<details>
<summary><strong>Monitor</strong> · Monitor Ramses, route traffic and build the dashboard</summary>

[Open Monitor issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3AMonitor%20sort%3Acreated-asc)

Start [Monitor 6/6 · Dashboard](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21) with local fixtures at any time, including while tasks 4 or 5 are waiting for integration results.

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#1 Distinguish a slow service from a Ramses outage](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) | — | Site and service decision table with tests | 3 |
| [2/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#5 Send one incident per affected service](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) | — | Retry-safe incident delivery | 4 |
| [3/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#9 Route clients safely and switch back to Ramses](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) | — | Stable client routing and controlled return | 5 |
| [4/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#15 Measure downtime and test a faster recovery setting](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/15) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Recovery timing comparison and raw trials | 3 |
| [5/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#17 Publish the Ramses design and test report](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/17) | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | Design and testing report | 3 |
| [6/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#21 Build the Ramses Operations Dashboard](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21) | — | Service routes, queue, capacity and incident timeline | 2 |

</details>

<details>
<summary><strong>Docker</strong> · Run Ramses and recover Voice in Docker</summary>

[Open Docker issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3ADocker%20sort%3Acreated-asc)

If task 4 is waiting, start [Docker 5/5 · #18](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) after task 3.

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#2 Build the Voice and Internet HTTP stand-ins](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) | — | Reusable image and a manual smoke test | 4 |
| [2/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#6 Recover Voice from a local Docker image](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/6) | — | A health-gated Docker worker | 4 |
| [3/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#10 Run Ramses in Compose and control its containers](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10) | — | Two controllable primaries and Docker controls | 4 |
| [4/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#13 Prove Voice failover and return to Ramses](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13) | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9), [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) | Voice outage and failback trace | 3 |
| [5/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#18 Search, pull and verify Docker images before a drill](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) | — | Docker image management and usage guide | 3 |

</details>

<details>
<summary><strong>QEMU</strong> · Recover Internet in a QEMU guest</summary>

[Open QEMU issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3AQEMU%20sort%3Acreated-asc)

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#3 Boot the Internet backup from a clean QEMU disk](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) | — | Reproducible VM boot and host access | 5 |
| [2/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#7 Start and verify the Internet guest automatically](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/7) | — | A health-gated QEMU worker | 4 |
| [3/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#11 Configure the Internet VM from prompts or YAML](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/11) | — | Validated VM configuration and controls | 3 |
| [4/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#14 Prove Internet failover and return to Ramses](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9), [#10](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10), [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) | Internet outage and failback trace | 3 |
| [5/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#19 Rehearse the drill and publish the operator manual](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/19) | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#18](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) | Rehearsed user manual | 3 |

</details>

<details>
<summary><strong>Control</strong> · Prioritize outages and manage capacity</summary>

[Open Control issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3AControl%20sort%3Acreated-asc)

If task 4 is waiting, start [Control 5/5 · #20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) after task 3.

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#4 Prioritize Voice and Internet under a capacity limit](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | — | Validated inventory and a priority queue | 4 |
| [2/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#8 Dispatch recovery and publish service state](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8) | — | Nonblocking dispatch and status API | 5 |
| [3/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#12 Change capacity and release backups after failback](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) | — | Live budget and safe reset | 3 |
| [4/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#16 Run a full Ramses outage with limited capacity](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Full-site outage and return timeline | 4 |
| [5/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#20 Test worker faults and capacity accounting](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | — | Fault handling regression suite | 2 |

</details>

## Integration map

[1 · Prove the components](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) → [2 · Automate](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) → [3 · Prepare the sites](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) → [4 · Test outages](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) → [5 · Verify and submit](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5)

```mermaid
---
config:
  htmlLabels: false
  flowchart:
    htmlLabels: false
    nodeSpacing: 36
    rankSpacing: 40
    subGraphTitleMargin:
      bottom: 10
---
flowchart TD
    subgraph tracks["Start in parallel"]
        D["Control<br/>#4 Queue<br/>#8 Dispatch<br/>#12 Reset"]
        A["Monitor<br/>#1 Probes<br/>#5 Alerts<br/>#9 Gateway"]
        UI["Monitor<br/>#21 Dashboard<br/>Local fixtures"]
        B["Docker<br/>#2 Image<br/>#6 Worker<br/>#10 Ramses"]
        C["QEMU<br/>#3 Guest<br/>#7 Worker<br/>#11 Controls"]
    end
    D --> S["Shared lab<br/>Monitor<br/>Control<br/>Ramses"]
    A --> S
    B --> S
    S --> V["#13 · Voice<br/>Docker<br/>Failover<br/>and return"]
    S --> I["#14 · Internet<br/>QEMU<br/>Failover<br/>and return"]
    C --> I
    V --> J(["Both drills<br/>passed"])
    I --> J
    J --> T["#15 · Timing"]
    J --> R["#16 Full site<br/>outage"]
    F["#20 Fault tests<br/>After #12"]
    L["#18 Images<br/>After #10"]
    F --> P["#17 · Report"]
    T --> P
    R --> P
    R --> U["#19 · Manual"]
    L --> U
    classDef shared fill:#fff3db,stroke:#bd7616,color:#693707
    classDef drill fill:#dff6ee,stroke:#2c8874,color:#104d42
    classDef submit fill:#eaf1ff,stroke:#4776bc,color:#142f56
    classDef track fill:#f0f3f9,stroke:#75839c,color:#233d5e
    style tracks fill:transparent,stroke:#b8c6db
    class D,A,B,C,UI,F,T,R,L track
    class S,J shared
    class V,I drill
    class P,U submit
```

**#13 and #14 can run in parallel.** Voice can start before QEMU is ready. Internet needs the Ramses services from #10, independently of the Voice test result. Use separate lab machines or take turns on one host.

Both drills must pass before #15 and #16. The arrows include the order of work within each track. [Task order](#task-order) lists the exact dependencies on teammates. [Follow the rehearsal](docs/operations.md#rehearsal) · [All issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues)

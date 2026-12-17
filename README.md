# PLAN B · Ramses exchange recovery

**Detect → Prioritize → Recover.** If Ramses goes offline and the alternate exchange can restore only one service, which one should come back first?

This university lab models Voice and Internet with two HTTP services. Clients keep one URL per service. The team will measure the interruption, verify recovery and switch traffic back to Ramses after it stabilizes. **Status** · Design and tasks ready. Implementation starts with the four first issues below.

[System architecture](#system-architecture) · [Team roles](docs/team.md) · [Start here](#start-here) · [Task order](#task-order) · [Integration map](#integration-map)

## System architecture

[Download editable diagram](docs/architecture.drawio) · [With team names](docs/team.md) · [Operations guide](docs/operations.md) · [Dashboard data flow](#dashboard-data-flow)

To move boxes and reconnect arrows, download the `architecture.drawio` file and open it in [diagrams.net](https://app.diagrams.net/) using **File → Open From → Device**. The GitHub preview below uses Mermaid.

```mermaid
flowchart TD
    user(["Stable client URL"]) --> gateway["Gateway · 8080"]
    subgraph site["Ramses · Docker Compose"]
        voice["Voice · 9001"]
        internet["Internet · 9002"]
        beat["Heartbeat · 9000"]
    end
    gateway -->|Normal route| voice
    gateway -->|Normal route| internet
    voice -.-> probe
    internet -.-> probe
    beat -.-> probe
    subgraph ctrl["Control"]
        probe["Health monitor<br/>Every 2 s · timeout 1 s"]
        probe -->|Three misses per service| incident["One incident per outage<br/>for each failed service"]
        probe -.->|Slow or heartbeat only| warn["Alert only"]
        incident --> queue["Controller<br/>Port 8000 · 5 s batch<br/>Voice first"]
        queue -.->|Status and budget| dashboard["Operations Dashboard<br/>Streamlit · 8501"]
        queue --> budget["Reserve CPU and RAM<br/>Queue if unavailable"]
    end
    subgraph rec["Recovery site"]
        docker["Docker worker<br/>Port 8101"]
        vm["QEMU worker<br/>Port 8102"]
        docker --> container["Voice container · 9101"]
        vm --> guest["Internet guest · 9102"]
        container --> check{"Healthy and<br/>correct identity?"}
        guest --> check
    end
    budget -->|Voice admitted| docker
    budget -->|Internet admitted| vm
    check -->|No| failed["Report failure<br/>Keep route unchanged"]
    check -->|Yes| change["Gateway checks backup<br/>Switch traffic, keep URL"]
    change -->|5 healthy checks + approval| back["Return to Ramses<br/>Verify traffic, then release"]
    classDef normal fill:#eaf1ff,stroke:#4776bc,color:#142f56
    classDef control fill:#fff3db,stroke:#bd7616,color:#693707
    classDef recovery fill:#dff6ee,stroke:#2c8874,color:#104d42
    classDef error fill:#ffeded,stroke:#ce7575,color:#74292b
    class voice,internet,beat,back normal
    class probe,incident,queue,budget,gateway control
    class docker,vm,container,guest,check,change recovery
    class warn,failed error
    class dashboard normal
    style site fill:#f5f8ff,stroke:#91aed7,color:#173f77
    style ctrl fill:#fffbf4,stroke:#d8ae6e,color:#663d04
    style rec fill:#f3fcf9,stroke:#77b7a7,color:#1c564c
```

Dashed lines show status updates. Three misses on **all three** Ramses endpoints mean the site is unreachable from Control. A heartbeat failure alone never starts a backup.

**Ramses** runs the primary services in Docker Compose. **Control** checks health, schedules recovery and directs traffic. **The recovery site** starts Voice in Docker and Internet in QEMU. The first drill uses three logical zones on one Linux host and simulates site loss by stopping only Ramses.

[How we detect an outage](docs/operations.md#detect) · [Who recovers first](docs/operations.md#prioritize) · [How we return](docs/operations.md#recover-and-return) · [Shared API and ports](docs/operations.md#shared-contract)

## Dashboard data flow

```mermaid
flowchart LR
    dashboard["Operations Dashboard<br/>Display JSON data"]
    backend["PLAN B backend"]
    dashboard -->|Stop container request| backend
    backend -->|JSON status and events| dashboard
    style dashboard fill:#eaf1ff,stroke:#4776bc,color:#142f56
    style backend fill:#172e49,stroke:#172e49,color:#ffffff
```

For a drill, the dashboard asks the backend to stop the selected Ramses container (Voice or Internet). It displays the JSON responses and subsequent status updates. The backend detects the outage and handles recovery.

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
| [Monitor 1/5 · #1](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) | `git switch monitor` | `monitor/` | Detect a simulated outage |
| [Docker 1/5 · #2](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) | `git switch docker` | `docker_worker/` | Run the Voice image |
| [QEMU 1/5 · #3](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) | `git switch qemu` | `qemu_worker/` | Reach a guest from the host |
| [Control 1/6 · #4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | `git switch orchestrator` | `orchestrator/` | Choose between two incidents |

Monitor and Control can start with Python alone. Docker needs Docker Engine and the Compose plugin. QEMU needs QEMU, `qemu-img` and a Linux guest image. Keep guest images and credentials outside Git.

For each task, test your changes, commit and push to your branch. Open a pull request into `main` with the test results and `Closes #N` using the GitHub issue number. Ask a teammate to review. Keep your branch after merge. Before the next task, run `git fetch origin` and `git merge origin/main` on your branch.

## Task order

Each track has five core tasks worth 18 estimated points. Control has one additional 2-point dashboard task. The number after **#** is the permanent GitHub issue number. **Needs** lists only required inputs from other tracks. A dash means you can proceed with your own work or test doubles. The [team diagram](docs/team.md) shows who works on each track. GitHub assignees are managed separately.

<details>
<summary><strong>Monitor</strong> · Monitor Ramses and switch client traffic</summary>

[Open Monitor issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues?q=is%3Aissue%20is%3Aopen%20label%3AMonitor%20sort%3Acreated-asc)

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#1 Distinguish a slow service from a Ramses outage](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) | — | Site and service decision table with tests | 3 |
| [2/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#5 Send one incident per affected service](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) | — | Retry-safe incident delivery | 4 |
| [3/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#9 Route clients safely and switch back to Ramses](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) | — | Stable client routing and controlled return | 5 |
| [4/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#15 Measure downtime and test a faster recovery setting](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/15) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Recovery timing comparison and raw trials | 3 |
| [5/5](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#17 Publish the Ramses design and test report](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/17) | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | Design and testing report | 3 |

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

If task 4 is waiting, start [Control 5/6 · #20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) after task 3. [Control 6/6 · Dashboard](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21) can start with fixtures at any time.

| Order | Task | Needs | Deliverable | Points |
| --- | --- | --- | --- | ---: |
| [1/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) | [#4 Prioritize Voice and Internet under a capacity limit](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | — | Validated inventory and a priority queue | 4 |
| [2/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) | [#8 Dispatch recovery and publish service state](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8) | — | Nonblocking dispatch and status API | 5 |
| [3/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) | [#12 Change capacity and release backups after failback](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) | — | Live budget and safe reset | 3 |
| [4/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) | [#16 Run a full Ramses outage with limited capacity](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) | Full-site outage and return timeline | 4 |
| [5/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#20 Test worker faults and capacity accounting](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) | — | Fault handling regression suite | 2 |
| [6/6](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5) | [#21 Build the Ramses Operations Dashboard](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21) | — | Service routes, queue, capacity and incident timeline | 2 |

</details>

## Integration map

[1 · Prove the components](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/1) → [2 · Automate](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/2) → [3 · Prepare the sites](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/3) → [4 · Test outages](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/4) → [5 · Verify and submit](https://github.com/Abdelrhman-Ameen/PLAN-B/milestone/5)

```mermaid
flowchart TD
    subgraph tracks["Start in parallel"]
        D["Control<br/>Queue → dispatch → reset<br/>#4 → #8 → #12"]
        A["Monitor<br/>Probes → alerts → gateway<br/>#1 → #5 → #9"]
        B["Docker<br/>Image → worker → Ramses<br/>#2 → #6 → #10"]
        C["QEMU<br/>Guest → worker → controls<br/>#3 → #7 → #11"]
    end
    D --> S["Shared lab ready<br/>Monitor + Control + Ramses"]
    A --> S
    B --> S
    S --> V["#13 · Voice<br/>Docker failover and return"]
    S --> I["#14 · Internet<br/>QEMU failover and return"]
    C --> I
    V --> J(["Both drills passed"])
    I --> J
    J --> T["#15 · Recovery timing"]
    J --> R["#16 · Full Ramses outage"]
    F["#20 · Fault tests<br/>After Control #12"]
    L["#18 · Image tools<br/>After Docker #10"]
    F --> P["#17 · Report"]
    T --> P
    R --> P
    R --> U["#19 · Operator manual"]
    L --> U
    classDef shared fill:#fff3db,stroke:#bd7616,color:#693707
    classDef drill fill:#dff6ee,stroke:#2c8874,color:#104d42
    classDef submit fill:#eaf1ff,stroke:#4776bc,color:#142f56
    classDef track fill:#f0f3f9,stroke:#75839c,color:#233d5e
    style tracks fill:#f9fbff,stroke:#b8c6db,color:#233d5e
    class D,A,B,C,F,T,R,L track
    class S,J shared
    class V,I drill
    class P,U submit
```

**#13 and #14 can run in parallel.** Voice can start before QEMU is ready. Internet needs the Ramses services from #10, independently of the Voice test result. Use separate lab machines or take turns on one host.

Both drills must pass before #15 and #16. The arrows include the order of work within each track. [Task order](#task-order) lists the exact dependencies on teammates. [Follow the rehearsal](docs/operations.md#rehearsal) · [All issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues)

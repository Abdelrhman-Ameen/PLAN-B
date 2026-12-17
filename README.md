# PLAN B · Ramses exchange recovery

**Detect → Prioritize → Recover.** If Ramses goes offline and the alternate exchange can restore only one service, which one should come back first?

This university lab models Voice and Internet with two HTTP services. Clients keep one URL per service. The team will measure the interruption, verify recovery and switch traffic back to Ramses after it stabilizes. **Status** · Design and tasks ready. Implementation starts with the four first issues below.

[Architecture without names](docs/architecture.svg) · [Team roles](docs/team.svg) · [Operations guide](docs/operations.md) · [Task order](#task-order) · [Integration map](#integration-map)

![Ramses, Control and the alternate exchange](docs/architecture.svg)

**Ramses** runs the primary services in Docker Compose. **Control** checks health, schedules recovery and directs traffic. **The recovery site** starts Voice in Docker and Internet in QEMU. The first drill uses three logical zones on one Linux host and simulates site loss by stopping only Ramses.

[How we detect an outage](docs/operations.md#detect) · [Who recovers first](docs/operations.md#prioritize) · [How we return](docs/operations.md#recover-and-return) · [Shared API and ports](docs/operations.md#shared-contract)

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
| [Control 1/5 · #4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) | `git switch orchestrator` | `orchestrator/` | Choose between two incidents |

Monitor and Control can start with Python alone. Docker needs Docker Engine and the Compose plugin. QEMU needs QEMU, `qemu-img` and a Linux guest image. Keep guest images and credentials outside Git.

For each task, test your changes, commit and push to your branch. Open a pull request into `main` with the test results and `Closes #N` using the GitHub issue number. Ask a teammate to review. Keep your branch after merge. Before the next task, run `git fetch origin` and `git merge origin/main` on your branch.

## Task order

Each track has its own **1–5** sequence and 18 estimated effort points. The number after **#** is the permanent GitHub issue number. **Needs** lists only required inputs from other tracks. A dash means you can proceed with your own work or test doubles. The [team diagram](docs/team.svg) shows who works on each track. GitHub assignees are managed separately.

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
flowchart TD
    subgraph local["Start together with local fixtures"]
        A["Monitor · probes #1 → incidents #5 → gateway #9"]
        B["Docker · image #2 → worker #6 → Ramses #10"]
        C["QEMU · guest #3 → worker #7 → controls #11"]
        D["Control · queue #4 → dispatch #8 → reset #12"]
    end
    A --> V["Voice failover and return #13"]
    A --> I["Internet failover and return #14"]
    B --> V
    B -->|Ramses primaries| I
    C --> I
    D --> V
    D --> I
    V --> T["Timing comparison #15"]
    I --> T
    V --> R["Full Ramses outage #16"]
    I --> R
    B --> L["Image tools #18"]
    D --> F["Fault tests #20"]
    T --> P["Report #17"]
    R --> P
    F --> P
    R --> U["Operator manual #19"]
    L --> U
```

Run the Voice and Internet drills in parallel on separate lab machines or one at a time on a shared host. Once both work, compare recovery times and test the whole site with limited capacity. [Follow the rehearsal](docs/operations.md#rehearsal) · [All issues](https://github.com/Abdelrhman-Ameen/PLAN-B/issues)

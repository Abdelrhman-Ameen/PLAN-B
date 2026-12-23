# PLAN B · Ramses exchange recovery

PLAN B is a university lab that simulates the loss of Ramses exchange. Internet, Voice, SMS and USSD are independent HTTP stand-ins. The lab measures how long clients lose service and how priority changes the recovery order.

## System architecture

```mermaid
---
config:
  theme: base
  flowchart:
    htmlLabels: false
    curve: stepAfter
    nodeSpacing: 22
    rankSpacing: 34
  themeVariables:
    lineColor: "#929292"
    clusterBkg: "#303030"
    clusterBorder: "#656565"
    titleColor: "#ffffff"
    textColor: "#ffffff"
    edgeLabelBackground: "#303030"
---
flowchart TB
    host("Physical Machine") --> control("Controller + Monitoring + Gateway")
    host --> qemu("QEMU")

    subgraph primary["VM 1 - Ramses Central"]
        linux1("Linux OS") --> hb1("Heartbeat Agent")
        linux1 --> docker1("Docker Engine")
        docker1 --> internet("Internet") & voice("Voice") & sms("SMS") & ussd("USSD")
    end

    subgraph backup["VM 2 - Backup Central"]
        linux2("Linux OS") --> hb2("Heartbeat Agent")
        linux2 --> worker("Docker Worker")
        linux2 --> docker2("Docker Engine")
        worker --> docker2
        docker2 --> ib("Internet Backup") & vb("Voice Backup") & sb("SMS Backup") & ub("USSD Backup")
    end

    qemu --> primary & backup
    control -.-> primary & backup
    classDef normal fill:#050505,stroke:#14654e,color:#fff;
    classDef heartbeat fill:#050505,stroke:#2aafff,color:#fff;
    classDef standby fill:#050505,stroke:#d6a535,color:#fff;
    class host,control,qemu,linux1,linux2,docker1,docker2,worker,internet,voice,sms,ussd normal;
    class hb1,hb2 heartbeat;
    class ib,vb,sb,ub standby;
    style primary fill:#303030,stroke:#656565,color:#fff
    style backup fill:#303030,stroke:#656565,color:#fff
```

[Move boxes in diagrams.net](docs/architecture.drawio) · [Editable Mermaid source](docs/architecture.mmd) · [Architecture with owners](docs/team.md) · [API and port map](docs/operations.md#shared-contract)

QEMU runs two Linux guests on one physical host. The host runs Control outside both guests. Ramses runs the four primaries. The backup guest stays running with cached images and starts backup containers on demand. The heartbeat agents run under Linux independently of Docker. Dashed arrows show host probes, routing and recovery requests. A shared host failure stops the entire lab.

## Recovery sequence

```mermaid
sequenceDiagram
    actor O as Operator
    participant R as Ramses VM
    participant M as Monitor
    participant C as Controller
    participant W as Backup Docker Worker
    participant G as Gateway
    O->>R: Stop the VM
    M->>R: Probe heartbeat and each primary
    M->>C: Send one incident per failed service
    Note over C: Collect for 5 seconds, rank, reserve CPU and RAM
    C->>W: Recover Voice
    W-->>C: Ready after health and identity checks
    G->>C: Read matching incident and backup URL
    G->>W: Probe the backup service endpoint
    Note over G: Switch Voice after verification
    O->>C: Raise the backup budget
    C->>W: Start queued backups as capacity allows
    O->>R: Restart the VM and primaries
    M->>R: Confirm five consecutive healthy checks
    O->>G: Approve return for the service
    G->>R: Route back and verify the primary
    G->>C: Request reset with the matching incident
    C->>W: Release the backup container
    W-->>C: Confirm release
    Note over C: Free the reservation
```

[Editable PlantUML source](docs/sequence.puml) · [Detection and failback rules](docs/operations.md#detect)

## Dashboard data flow

```mermaid
sequenceDiagram
    participant D as Operations Dashboard
    participant B as PLAN B backend
    D->>B: Request a confirmed stop of one Ramses container
    D->>B: Read status
    B-->>D: JSON services, routes, budget and alerts
```

[Dashboard task #21](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21)

## Start here

Use Linux and Python 3.11 or later. QEMU and Docker Compose are needed for the live lab. Start with the [local fixtures](docs/operations.md#shared-contract).

```sh
gh repo clone Abdelrhman-Ameen/PLAN-B
cd PLAN-B
python3 -m venv .venv
source .venv/bin/activate
python -m pip install pytest pyyaml requests fastapi uvicorn httpx
```

| Person | Track branch | Start with |
| --- | --- | --- |
| Mariam | `monitor` | [#1](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) Monitor decisions |
| Farha | `docker` | [#26](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/26) Worker and [#27](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/27) Compose |
| Hassan | `qemu` | [#3](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) Linux guests |
| Abdelrahman | `orchestrator` | [#4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) Scheduler |

Fetch `main` into your track to pick up the contract. Open task PRs into your track branch with test results and `Refs #N`. Keep the branch after merging. Use `Closes #N` on the integration PR into `main` when the task is ready to land there.

## Task order

The issue number after `#` is its permanent GitHub number. The native GitHub dependencies below apply to work that needs another track's output. Docker follow-ups extend the previously merged implementation.

<details>
<summary><strong>Mariam</strong> · Monitor · <code>monitor</code></summary>

| Order | Issue | Cross-track inputs |
| --- | --- | --- |
| Four primary health URLs and the two guest heartbeat URLs from the operations guide. | [#1](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/1) Classify service and site health | — |
| Your probes from #1 and a fake controller implementing the shared API. | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) Send one incident per failed service | — |
| Your monitor and fake primary, backup and controller endpoints. Use the configured host-forwarded URLs. | [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) Route clients safely between the two guests | — |
| Successful Voice and Internet drills in #13 and #14 and gateway timestamps. | [#15](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/15) Measure Docker recovery and compare batch windows | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) |
| Timing evidence from #15, full outage from #16, and controller fault checks from #20. | [#17](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/17) Publish the Ramses design and evidence report | [#15](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/15), [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16), [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) |
| Fake backend initially; live contract from #12 and the fault adapter from #27. | [#21](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21) Build the Ramses Operations Dashboard | — |

Start the dashboard with fixtures while #12 and #27 are in progress.

</details>

<details>
<summary><strong>Farha</strong> · Docker · <code>docker</code></summary>

| Order | Issue | Cross-track inputs |
| --- | --- | --- |
| Completed | [#2](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/2) HTTP stand-ins · merged in PR #22 | — |
| Completed | [#6](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/6) Voice worker · merged in PR #23 | — |
| Completed | [#10](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/10) Primary Compose and menu · merged in PR #24 | — |
| Completed | [#18](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/18) Image tools · merged in PR #25 | — |
| Existing worker on docker, the shared inventory and fake CLI and HTTP fixtures. | [#26](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/26) Extend the recovery worker to all four services | — |
| Existing image, menu and Compose stack on docker, and the shared port map. Use a local Compose project until guests are ready. | [#27](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/27) Adapt Ramses Compose and demo images for the two-VM lab | — |
| Configured guest networking and heartbeat, controller and gateway, and the updated Docker worker and Compose deployment. | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13) Prove Voice failover and return across the two guests | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9), [#11](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/11), [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12), [#26](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/26), [#27](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/27) |

</details>

<details>
<summary><strong>Hassan</strong> · QEMU · <code>qemu</code></summary>

| Order | Issue | Cross-track inputs |
| --- | --- | --- |
| A Linux lab host, QEMU and a prepared Linux image. | [#3](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/3) Provision two independent Linux guests | — |
| Two guests from #3 and local fixture listeners using the shared port table. | [#7](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/7) Connect Control to both guests | — |
| Guests and network from #3 and #7. | [#11](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/11) Run guest heartbeat agents and add VM controls | — |
| Guest controls, controller and gateway, and the updated Docker worker and Compose deployment. | [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) Prove Internet recovery across the two guests | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5), [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9), [#11](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/11), [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12), [#26](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/26), [#27](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/27) |
| Provisioning and port map, the full outage trace #16 and the image preparation guide #18. | [#19](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/19) Publish the two-guest operator runbook | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) |

</details>

<details>
<summary><strong>Abdelrahman</strong> · Control · <code>orchestrator</code></summary>

| Order | Issue | Cross-track inputs |
| --- | --- | --- |
| Shared services.yaml, Python, PyYAML and a controllable clock. | [#4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4) Prioritize recovery within the backup budget | — |
| Scheduler #4 and a fake Docker worker at the configured host endpoint. | [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8) Dispatch all recoveries to the backup Docker worker | — |
| Controller #8 and fake worker/gateway fixtures. | [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) Change capacity and release backups after failback | — |
| Working Voice and Internet integration traces #13 and #14. | [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) Run a complete Ramses VM outage with limited capacity | [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13), [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14) |
| Controller #12, fake gateway, fake worker and fake clock. | [#20](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/20) Test worker faults and resource accounting | — |

Start #20 after #12 while #16 waits for the live drills.

</details>

## Integration map

```mermaid
flowchart LR
    M["Monitor #1, #5, #9"] --> V["Voice drill #13"]
    M --> I["Internet drill #14"]
    D["Docker #26, #27"] --> V & I
    Q["QEMU #3, #7, #11"] --> V & I
    C["Control #4, #8, #12"] --> V & I
    C --> T["Fault tests #20"]
    V & I --> F["Full VM outage #16"]
    V & I --> L["Timing #15"]
    F & L & T --> R["Report #17"]
    F --> O["Operator runbook #19"]
    U["Dashboard #21 with fixtures"] -.->|Live status and stop| C
    U -.-> D
```

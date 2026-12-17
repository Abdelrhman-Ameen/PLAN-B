# PLAN B · Ramses exchange recovery

## Team architecture

[Download editable diagram](team.drawio) · [Without names](../README.md#system-architecture) · [Operations guide](operations.md) · [Dashboard data flow](#dashboard-data-flow)

To move boxes and reconnect arrows, download the `team.drawio` file and open it in [diagrams.net](https://app.diagrams.net/) using **File → Open From → Device**. The GitHub preview below uses Mermaid.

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
    user(["Client URL"]) --> gateway["Mariam<br/>Gateway<br/>Port 8080"]
    subgraph site["Ramses · Farah · Compose"]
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
        probe["Mariam<br/>Control<br/>Health checks<br/>Poll every 2 s<br/>Timeout 1 s"]
        probe -->|3 misses| incident["One incident<br/>per service"]
        probe -.->|Slow response| warn["Alert only"]
        incident --> queue["Abdelrahman<br/>Controller<br/>Port 8000<br/>5 s batch<br/>Voice first"]
        queue -.->|Status| dashboard["Abdelrahman<br/>Dashboard<br/>Streamlit<br/>Port 8501"]
        queue --> budget["Reserve CPU<br/>and RAM<br/>Wait if full"]
    end
    subgraph rec["Recovery site"]
        docker["Farah<br/>Docker worker<br/>Port 8101"]
        vm["Hassan<br/>QEMU worker<br/>Port 8102"]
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

**Dashboard owner** · Abdelrahman

Select **Voice** or **Internet** to request a stop at Ramses. The dashboard displays the JSON updates as the backend detects the outage and recovers the service.

[Editable diagram](dashboard.drawio) · [Dashboard task #21](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21)

[Task order and first issues](../README.md#task-order) · [Integration map](../README.md#integration-map)

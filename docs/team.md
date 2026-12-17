# PLAN B · Ramses exchange recovery

## Team architecture

[Download editable diagram](team.drawio) · [Without names](../README.md#system-architecture) · [Operations guide](operations.md) · [Dashboard data flow](#dashboard-data-flow)

To move boxes and reconnect arrows, download the `team.drawio` file and open it in [diagrams.net](https://app.diagrams.net/) using **File → Open From → Device**. The GitHub preview below uses Mermaid.

```mermaid
flowchart TD
    user(["Stable client URL"]) --> gateway["Mariam · Gateway · 8080"]
    subgraph site["Ramses · Farah · Docker Compose"]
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
        probe["Mariam · Health monitor<br/>Every 2 s · timeout 1 s"]
        probe -->|Three misses per service| incident["One incident per outage<br/>for each failed service"]
        probe -.->|Slow or heartbeat only| warn["Alert only"]
        incident --> queue["Abdelrahman · Controller<br/>Port 8000 · 5 s batch<br/>Voice first"]
        queue -.->|Status and budget| dashboard["Abdelrahman · Dashboard<br/>Streamlit · 8501"]
        queue --> budget["Reserve CPU and RAM<br/>Queue if unavailable"]
    end
    subgraph rec["Recovery site"]
        docker["Farah · Docker worker<br/>Port 8101"]
        vm["Hassan · QEMU worker<br/>Port 8102"]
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

## Dashboard data flow

```mermaid
flowchart LR
    dashboard["Abdelrahman · Dashboard<br/>Display JSON data"]
    backend["PLAN B backend"]
    dashboard -->|Stop container request| backend
    backend -->|JSON status and events| dashboard
    style dashboard fill:#eaf1ff,stroke:#4776bc,color:#142f56
    style backend fill:#172e49,stroke:#172e49,color:#ffffff
```

For a drill, the dashboard asks the backend to stop the selected Ramses container (Voice or Internet). It displays the JSON responses and subsequent status updates. The backend detects the outage and handles recovery.

[Editable diagram](dashboard.drawio) · [Dashboard task #21](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/21)

[Task order and first issues](../README.md#task-order) · [Integration map](../README.md#integration-map)

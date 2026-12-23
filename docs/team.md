# Team architecture

[Architecture without names](../README.md#system-architecture) · [Editable team diagram](team.drawio) · [Task order](../README.md#task-order)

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
    host("Physical Machine") --> control("Control: Abdelrahman and Mariam")
    host --> qemu("QEMU - Hassan")

    subgraph primary["VM 1 - Ramses Central"]
        linux1("Linux OS") --> hb1("Heartbeat Agent")
        linux1 --> docker1("Docker Engine - Farha")
        docker1 --> internet("Internet") & voice("Voice") & sms("SMS") & ussd("USSD")
    end

    subgraph backup["VM 2 - Backup Central"]
        linux2("Linux OS") --> hb2("Heartbeat Agent")
        linux2 --> worker("Docker Worker - Farha")
        linux2 --> docker2("Docker Engine - Farha")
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

Abdelrahman owns the Controller. Mariam owns the Monitor, Gateway and Operations Dashboard. Hassan owns both QEMU guests, their network and the Linux heartbeat agents. Farha owns the Docker services, primary fault adapter and backup worker.

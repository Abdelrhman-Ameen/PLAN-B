# Controller fault drill results

Controller tested at `1429a6b9cae201f3d4427f439ef2b72541c45aaf` (budget and reset). The tests added in the same PR as this report exercise that revision without changing the Controller. The fixtures use a fake clock and HTTP responses from a fake Worker, Gateway and primary services.

Run from the repository root with the dependencies in the [Controller guide](../../orchestrator/README.md).

```sh
python -m pytest -q tests/orchestrator
```

Local verification on Python 3.12 passed 48 tests, including 8 in the fault drill file. The test environment reported one dependency deprecation warning from Starlette's TestClient.

| Scenario | Expected | Observed |
| --- | --- | --- |
| Invalid Worker URL or conflicting port | Reject the inventory before dispatch | Both invalid fields were reported |
| Conflicting incident IDs | Reject the ID reused for another service and a new ID for an already active service | Both returned 409. An exact replay returned 202 and sent no second recovery request |
| Worker returns HTTP 503, malformed JSON, a list, a wrong incident ID or the wrong URL | Report failure and keep the reservation without advertising a backup URL | All five returned a failed service state. Voice kept its verified Worker result |
| Worker allocates Internet, then the recovery reply is lost | Keep the allocation accounted for. A replay must not start it again or let SMS use reserved capacity | Internet still owned its backup, its recovery call count remained one, and SMS stayed queued |
| Gateway still routes to backup | Reject an early reset without contacting release | Reset returned 409 with zero release requests |
| Release returns 503 or the response is lost after removing the container | Retain the reservation until a confirmed retry | Both reset attempts returned 503. Capacity remained reserved while Voice remained ready and SMS stayed queued |
| Worker confirms release on retry | Free the reservation once, admit SMS once and accept reset replays without calling the Worker again | One simulated removal, one SMS recovery and no extra release for the completed reset. Remaining reservations matched Voice and SMS |

## Controller restart

The restart test created a fresh Controller while retaining the fake Worker's running backup. After restart the Controller had no incident, queue or reservation for Voice, while the Worker still owned the backup. The default `primary` state after restart is not proof that traffic has returned. Before resuming scheduling after a restart in the lab, check which services the Gateway is serving, reconcile existing Worker allocations and confirm cleanup or account for their resources. This revision has no durable incident state or automatic reconciliation.

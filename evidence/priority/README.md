# Ramses site outage drill

This drill cuts power to the dedicated Ramses lab guest. It uses the same four client URLs throughout the outage and the operator-approved return. It reads incidents from the Monitor and starts replacements only through the Controller. The fixture is separate from the QEMU drill.

## Run the scheduler fixture

From the Controller checkout, with the dependencies in the [Controller guide](../../orchestrator/README.md):

```sh
python -m orchestrator.site_outage_drill --fixture
python -m pytest -q tests/orchestrator
```

[Fixture output](scheduler-fixture.json) contains a run of the real Scheduler with a fake clock and reverse incident arrival order. It checks both the default priority and an inventory with Voice and Internet priorities exchanged. Both scenarios release all reservations. This evidence covers simulation of the policy and resource accounting.

## Run the live drill

1. Use linked Git worktrees for this Controller branch and the `qemu` branch that includes PR #42. The Controller checkout, Monitor ref and `qemu` checkout must share the Git object store. Use Python 3.12 or later with the dependencies in the Controller guide. Run the commands below from that virtual environment.
2. In the `qemu` checkout, set `PLANB_LAB_DIR` to the absolute path of a dedicated lab directory. [Create, start and deploy both guests](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/qemu/docs/internet-recovery.md). Use at least 4 vCPUs and 3072 MiB for the backup guest to leave room for the OS and Worker above the 2048 MiB workload cap. Leave both guests running. Make sure ports `8000`, `8001` and `8080` are free and that the Worker owns no old backups. Each run starts its own host Control processes.
3. Run from the Controller checkout. Replace the two paths and pick a new filename. Pass `--ramses-vcpus` and `--ramses-ram-mib` if you initially started Ramses with non-default limits. Pin `--controller-ref` and `--monitor-ref` to test specific commits. The default uses this checkout's committed `HEAD` and `origin/main`.

```sh
python -m orchestrator.site_outage_drill --qemu-root /path/to/qemu-worktree --lab-dir /path/to/dedicated-lab --power-cut-ramses --trace evidence/priority/ramses-full-outage.jsonl
```

The trace records the versions, fault, site alert, four incidents, budget snapshots, routes, returns, Docker creation events and final reservations. The script expects Voice at `1 CPU / 1024 MiB`, Internet after `2 CPUs / 2048 MiB`, and SMS and USSD after `4 CPUs / 2048 MiB`. It checks that queued URLs return 503 and each admitted URL serves the matching verified backup. After return it verifies primary routes and cleanup. Each admitted service must have exactly one Worker-managed container creation event.

If a step fails after the power cut, the drill stops its host Control processes, restores Ramses and attempts to release only the backups linked to incidents it recorded. Check any `cleanup_incomplete` event before rerunning. Controller state is per-run and in memory. Establish the baseline state again before collecting another trace.

## Completion evidence for #16

[The 26 December 2026 live trace](ramses-full-outage.jsonl) passed on two QEMU 10.2.1 guests in an isolated Ubuntu WSL2 lab using software emulation. Ramses used 2 vCPUs and 1536 MiB. Backup used 4 vCPUs and 3072 MiB. The Linux lab Gateway listened on `127.0.0.1:8080` while the Windows Apache service continued serving its own port 8080.

The run used Controller and drill commit `4992270`, Monitor and Gateway from `main` at `51e439d`, QEMU at `559b291`, and the Docker deployment at `bf1401e`. The Monitor emitted one site alert and accepted four distinct incidents after the power cut. The Gateway served the verified Voice backup at the first budget, added Internet at the second, and added SMS and USSD at the third. All four approved returns succeeded on their first request, with the same client URLs verified back on their primaries. Docker recorded one backup creation per incident. No backup containers remained and the Controller reported `0 CPU / 0 MiB` reserved with an empty queue.

The timestamps show when each stage was verified. They do not represent a continuous client-interruption benchmark. The separate Voice and Internet integration traces are tracked in [#13](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/13) and [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14).

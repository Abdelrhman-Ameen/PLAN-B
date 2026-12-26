# Recovery timing across the two guests

The campaign compares the existing 5-second Controller batch window with a 2-second setting for Voice and Internet. The tracked configuration stays at 5 seconds. The script overrides the batch setting only in the temporary Control directory for each trial. It runs three trials per service per window, balances trial order across repetitions, and starts each trial with a fresh Controller, Monitor and Gateway. Both QEMU guests and the cached Docker image are reused. The only induced fault in each trial is a stop of the selected primary container.

The Console logs report passed and failed trials. The JSONL evidence contains the exact Git revisions, UTC event timestamps, per-trial monotonic offsets, fault request and acknowledgement, incident and queue observations, backup readiness, verified route, client samples, approved return, and pass or failure. The other services have separate client pollers. Their probe counts and misses are recorded for each trial.

## Repeat the campaign

1. Use a QEMU worktree that includes [PR #42](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/42). Prepare and deploy both dedicated guests using the [QEMU guide](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/qemu/docs/internet-recovery.md). Keep them running. Keep ports `8000`, `8001` and `8080` free on the lab host. The script starts and stops its own host Control processes.
2. Install the [Controller dependencies](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/orchestrator/orchestrator/README.md) in a Python 3.12+ virtual environment. Run this from the monitor worktree. The QEMU checkout must be able to resolve the Control refs. Pass the Docker ref that was deployed by `qemu_lab.deploy`.

```sh
python benchmarks/recovery_timing.py \
  --qemu-root /path/to/qemu-worktree --lab-dir /path/to/dedicated-lab \
  --controller-ref c29b3835a9f7f181e444ba2f1f2957efa701b432 \
  --monitor-ref 63a23bc4a0f1b7eb2e924f2f965694d479988ea6 \
  --docker-ref bf1401ea7e7ca779b4000e85699e1005b735dc70 \
  --output evidence/timing/repeat.jsonl
python benchmarks/recovery_timing.py --summarize evidence/timing/repeat.jsonl
python -m pytest -q tests/benchmarks
```

## Recorded result

The [26 December 2026 raw campaign](recovery-timing.jsonl) ran under KVM in Ubuntu WSL2, with 4 vCPUs and 3072 MiB per guest. All 12 trials passed, with no non-primary response in 3,582 unaffected-service checks. The earlier Internet integration report includes a failed trial caused by a failback race. The revisions for this campaign include the [Gateway fix](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/44). [Earlier Internet recovery results](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/559b2917a123ad21f44ac5766f6ac5ec87302f72/docs/internet-recovery.md#results)

| Service | Batch | Passed / attempted | First backup response after fault request, median (range) | Observed interruption, median | Largest backup observation gap |
| --- | ---: | ---: | ---: | ---: | ---: |
| Voice | 5 s | 3 / 3 | 13.12 s (12.70 to 17.07 s) | 10.77 s | 0.31 s |
| Voice | 2 s | 3 / 3 | 10.12 s (9.70 to 11.04 s) | 7.77 s | 0.29 s |
| Internet | 5 s | 3 / 3 | 13.12 s (12.45 to 13.79 s) | 10.77 s | 0.29 s |
| Internet | 2 s | 3 / 3 | 10.12 s (9.70 to 11.04 s) | 7.77 s | 0.29 s |

The first interval starts when the lab requests the stop. The stop itself happens between that request and its `204` acknowledgement. The observed interruption starts when the client receives its first unavailable result and ends when it receives its first valid backup reply. The nominal client and status polling period is 250 ms. Observed readiness and switch timestamps therefore have sampling delay. The backup observation gap runs from the start of the last unavailable sample to the end of the first valid backup sample. It includes actual sampling and request latency at that boundary. Failed attempts count in the denominator, and their measurements are kept out of the success median. With three trials per cell, the ranges are descriptive and the results apply to this specific lab workload.

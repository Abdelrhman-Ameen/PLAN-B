# Internet recovery across the two guests

**Status: worker stage only.** This drill stops the Internet primary in Ramses and recovers it in the backup guest by calling the Docker Worker directly. The Monitor, Controller and Gateway are not part of it yet, so it does not complete [#14](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/14).

## Run it

[Create both guests](../qemu_lab/README.md#create-the-guests) first. Then, from the repository root:

```sh
git fetch origin
python -m qemu_lab.lab start ramses backup
python -m qemu_lab.lab wait ramses backup
python -m qemu_lab.deploy ramses backup
python -m qemu_lab.internet_drill
```

`deploy` copies the Docker track from `origin/docker` (change it with `--ref`), builds `planb/demo:v1` in each guest, and starts the primaries, fault adapter and worker. The first build downloads `python:3.12-alpine` from Docker Hub. Later, `--skip-build` reuses the cached image.

The fault adapter and worker start at boot. The primaries do not, because Compose sets `restart: "no"`. After restarting Ramses, run `python -m qemu_lab.deploy ramses --skip-build`.

## What it checks

1. All four primaries and both heartbeats answer, and no backup container exists.
2. The fault adapter stops only Internet.
3. The worker returns `ready` with the matching incident ID and `http://127.0.0.1:9102`.
4. That URL returns `service_id: internet` and `role: backup`, and Internet is the only backup container.
5. Sending the same incident again reuses the same container.
6. The restored primary passes five consecutive checks, two seconds apart.
7. Release returns 204 twice, the container is gone, and the primary still answers.
8. Voice, SMS and USSD answer from their primaries throughout.

If a step fails, the drill restores the primary and independently retries release of its own incident up to three times if recovery was requested. Cleanup requires an HTTP 204 response and confirmation that the Internet backup is gone. If either action cannot be verified, the trace reports incomplete cleanup and the drill fails with both the original error and the cleanup errors. Each run writes a trace to `.lab/drills/`.

## Results

Four runs on 25 December 2026 passed, one of them after restarting both guests. They used `origin/docker` at `bf1401e`. [Recorded trace of the last run](evidence/internet-worker-drill.jsonl).

| Measurement | Result |
| --- | --- |
| Worker request to `ready` | 8.1, 8.6, 8.9 and 9.5 s (limit: 30 s) |
| Checks missed by Voice, SMS and USSD | 0 of 432 |
| Backup containers left after release | 0 |

The host was Windows 10 with QEMU in software emulation, with 1024 MiB for Ramses and 2048 MiB for Backup. Expect different times on Linux with KVM.

**Slow health checks in emulation:** the Compose health check starts Python inside each container. That took about 7.5 s here against its 2-second timeout, so Docker reported healthy services as `unhealthy` and `up --wait` failed. Without KVM, `deploy` relaxes that timing with a Compose override inside the guest. It always judges the primaries by their HTTP replies from the host.

## Still to do for #14

| Remaining check | Needs |
| --- | --- |
| The failure creates one Internet incident automatically | [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) |
| The Controller reserves capacity, calls the worker, and holds no Internet reservation after cleanup | [#4](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/4), [#8](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/8), [#12](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/12) |
| The same client URL serves the backup and then the primary after an approved return | [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) |

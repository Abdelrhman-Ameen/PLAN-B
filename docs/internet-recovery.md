# Internet recovery across the two guests

There are two drills. Both stop only the Internet primary in Ramses.

| Drill | What it proves |
| --- | --- |
| [Full drill](#full-drill) | A client using one URL is moved to the backup and back by the Monitor, Controller and Gateway |
| [Worker drill](#worker-drill) | The backup worker alone can start, reuse and release the Internet backup |

## Prepare

[Create both guests](../qemu_lab/README.md#create-the-guests) first. Then, from the repository root:

```sh
python -m pip install pyyaml fastapi uvicorn httpx
git fetch origin
python -m qemu_lab.lab start ramses backup
python -m qemu_lab.lab wait ramses backup
python -m qemu_lab.deploy ramses backup
```

`deploy` copies the Docker track from `origin/docker` (change it with `--ref`), builds `planb/demo:v1` in each guest, and starts the primaries, fault adapter and worker. The first build downloads `python:3.12-alpine` from Docker Hub. Later, `--skip-build` reuses the cached image.

The fault adapter and worker start at boot. The primaries do not, because Compose sets `restart: "no"`. After restarting Ramses, run `python -m qemu_lab.deploy ramses --skip-build`.

## Full drill

```sh
python -m qemu_lab.internet_auto_drill
```

The command runs the Controller from `origin/orchestrator`, and the Monitor and Gateway from `origin/main`, on the host. Change them with `--controller-ref` and `--monitor-ref`. Ports 8000, 8001 and 8080 must be free, and only one drill can run at a time: a second one is refused until the first has finished cleaning up. It stops all three programs when it ends. Each run keeps its files and logs in its own folder under `.lab/control/`, which you can delete afterwards.

### What it checks

A test client requests `http://127.0.0.1:8080/app/internet` throughout, pausing 0.25 s between requests. In the recorded runs that was a little over one request a second.

1. The fault adapter stops the Internet primary.
2. The Monitor opens one incident, and the Controller accepts it and reserves 1 CPU and 1024 MiB.
3. The Controller reports the backup ready, and the Gateway moves the client to it under the same incident ID.
4. Once the restored primary has passed five checks, the drill approves the return with `POST /rearm/internet`.
5. The same URL returns the primary. The backup container is gone and no capacity is reserved.
6. Voice, SMS and USSD stay on their primaries, with no incident and no missed check.

The client must see exactly `primary`, `unavailable`, `backup`, `primary`. If a step fails, the drill stops Control, restores the primary and releases its own backup. It saves the incident ID as soon as the Monitor or Controller shows it, so losing the Monitor does not prevent the release. If it never saw an ID and a backup exists, it leaves that backup alone and reports `cleanup_incomplete`.

### Results

Four runs on 26 December 2026 passed, with `origin/docker` at `bf1401e`, the Controller at `a787597`, and the Monitor and Gateway at `f757700`. [Recorded trace of the last run](evidence/internet-full-drill.jsonl).

| Measurement | Run 1 | Run 2 | Run 3 | Run 4 |
| --- | ---: | ---: | ---: | ---: |
| Client outage, primary to backup | 20.8 s | 21.4 s | 23.1 s | 26.7 s |
| Approved return request | not timed | 2.0 s | 2.1 s | 2.8 s |
| Missed checks on other services | 0 of 180 | 0 of 186 | 0 of 186 | 0 of 243 |

The outage includes the Monitor's three misses and the Controller's 5-second batch window. In a separate run with the backup image removed, recovery failed as intended, and the drill restored the primary and left no backup container.

After the cleanup and log-folder fixes, one more run passed (outage 21.0 s, return 2.2 s, 0 of 180 checks missed) while a second copy was started mid-run and refused. In another run the Monitor was killed once the backup was up. The drill failed as intended, released the backup with the saved incident ID and restored the primary.

The host was Windows 10 with QEMU in software emulation, with 1024 MiB for Ramses and 2048 MiB for Backup. Expect different times on Linux with KVM, which is not tested yet.

**Gateway fixes since these runs:** in one of the first seven runs, the Gateway's background sync undid a return that had just been approved, and the Controller refused it with 409. The Gateway also waited only 2 seconds for the Controller's reset. [PLAN-B#44](https://github.com/Abdelrhman-Ameen/PLAN-B/pull/44) fixed both: an approved route is no longer overwritten, and the wait is now 65 seconds. One full drill with that version (`51e439d`) passed on the first approval, with a 21.8 s outage, a 2.3 s return and 0 of 186 checks missed.

The drill still approves again after a 409, up to three times, and records each refusal in the trace.

## Worker drill

```sh
python -m qemu_lab.internet_drill
```

This calls the worker directly, so it needs no Control programs.

### What it checks

1. All four primaries and both heartbeats answer, and no backup container exists.
2. The fault adapter stops only Internet.
3. The worker returns `ready` with the matching incident ID and `http://127.0.0.1:9102`.
4. That URL returns `service_id: internet` and `role: backup`, and Internet is the only backup container.
5. Sending the same incident again reuses the same container.
6. The restored primary passes five consecutive checks, two seconds apart.
7. Release returns 204 twice, the container is gone, and the primary still answers.
8. Voice, SMS and USSD answer from their primaries throughout.

If a step fails, the drill restores the primary and independently retries release of its own incident up to three times if recovery was requested. Cleanup requires an HTTP 204 response and confirmation that the Internet backup is gone. If either action cannot be verified, the trace reports incomplete cleanup and the drill fails with both the original error and the cleanup errors. Each run writes a trace to `.lab/drills/`.

### Results

Four runs on 25 December 2026 passed, one of them after restarting both guests. They used `origin/docker` at `bf1401e`. [Recorded trace of the last run](evidence/internet-worker-drill.jsonl).

| Measurement | Result |
| --- | --- |
| Worker request to `ready` | 8.1, 8.6, 8.9 and 9.5 s (limit: 30 s) |
| Checks missed by Voice, SMS and USSD | 0 of 432 |
| Backup containers left after release | 0 |

The host was Windows 10 with QEMU in software emulation, with 1024 MiB for Ramses and 2048 MiB for Backup. Expect different times on Linux with KVM.

**Slow health checks in emulation:** the Compose health check starts Python inside each container. That took about 7.5 s here against its 2-second timeout, so Docker reported healthy services as `unhealthy` and `up --wait` failed. Without KVM, `deploy` relaxes that timing with a Compose override inside the guest. It always judges the primaries by their HTTP replies from the host.

# QEMU guests

`qemu_lab` creates and runs the two Linux guests: `ramses` (VM 1) and `backup` (VM 2). Each has its own writable disk on top of one read-only Debian 13 base image. Control stays on the host.

## Prerequisites

- Python 3.11 or later with `pyyaml`, plus `ssh` and `ssh-keygen`.
- QEMU. On Debian or Ubuntu: `sudo apt install qemu-system-x86 qemu-utils`. On Windows, install it and set `PLANB_QEMU_DIR` to its folder.
- About 10 GB of free disk space, and free RAM for both guests.
- On Linux, access to `/dev/kvm` (usually through the `kvm` group). Without it the lab falls back to software emulation, which is many times slower.

## Create the guests

Run everything from the repository root.

```sh
python -m qemu_lab.lab fetch
python -m qemu_lab.lab create ramses backup
python -m qemu_lab.lab start ramses backup
python -m qemu_lab.lab wait ramses backup
```

`fetch` downloads the pinned image and checks its SHA-512. Use `fetch --image FILE` if you already have it. The first boot installs Docker Engine, Compose and the worker's Python packages from Debian, so it needs Internet access. `wait` returns when that has finished.

## Daily use

```sh
python -m qemu_lab.lab stop ramses
python -m qemu_lab.lab start ramses
python -m qemu_lab.lab ssh backup
python -m qemu_lab.lab ssh backup docker version
```

Every command names its guests, so either one can be stopped and started alone. For a clean guest, stop it, then run `destroy ramses --yes` and `create ramses`. That deletes everything on that guest's disk.

| Guest | vCPU | RAM | Guest address | SSH | QEMU control |
| --- | ---: | ---: | --- | ---: | ---: |
| `ramses` | 4 | 3072 MiB | 192.168.51.10 | 2201 | 4401 |
| `backup` | 4 | 3072 MiB | 192.168.52.10 | 2202 | 4402 |

Ports are on host loopback only. Any local user on the host can reach the QEMU control ports, so use a machine you trust. Sizes and ports are in [guests.yaml](guests.yaml). On a small host, override the size for one run with `start ramses --vcpus 2 --ram-mib 1024`. The recovery budget in the [operations guide](../docs/operations.md#recover-and-return) assumes the full backup size.

## Heartbeat

Each guest runs a small HTTP agent directly under systemd, with no dependency on Docker. It starts at boot.

```sh
curl http://127.0.0.1:9000/health   # {"site_id": "ramses"}
curl http://127.0.0.1:9100/health   # {"site_id": "backup"}
```

New guests get the agent on first boot. To add or update it on running guests, use `python -m qemu_lab.lab install-agent ramses backup`.

## Outage drills

```sh
python -m qemu_lab.lab status ramses backup
python -m qemu_lab.lab stop ramses --force
python -m qemu_lab.lab start ramses
python -m qemu_lab.lab wait ramses
```

`stop` shuts Linux down cleanly. `stop --force` cuts the power, which is the sudden site loss the drill needs. Both check the VM's name first and act only on the guests you list. A forced stop can lose data written in the last few seconds.

To show that the heartbeat is independent of Docker, stop Docker inside Ramses. Stop its socket too, or the next Docker command starts it again.

```sh
python -m qemu_lab.lab ssh ramses sudo systemctl stop docker.socket docker.service
python -m qemu_lab.lab status ramses
python -m qemu_lab.lab ssh ramses sudo systemctl start docker.service
```

To deploy the containers and worker and run the Internet drill, see [Internet recovery](../docs/internet-recovery.md). For the full outage drill, follow the [operator runbook](../docs/runbook.md).

## Networking

Each guest has its own private QEMU network. Control reaches a guest only through these forwards, which listen on `127.0.0.1`. Host and guest port numbers are the same, except for SSH.

| Host port | Guest | Service |
| ---: | --- | --- |
| 9000 | `ramses` | Linux heartbeat |
| 9001, 9002, 9003, 9004 | `ramses` | Voice, Internet, SMS and USSD primaries |
| 8103 | `ramses` | Fault adapter |
| 9100 | `backup` | Linux heartbeat |
| 9101, 9102, 9103, 9104 | `backup` | Voice, Internet, SMS and USSD backups |
| 8101 | `backup` | Docker Worker |
| 2201, 2202 | `ramses`, `backup` | SSH |

Inside a guest, services must listen on that guest's address: set `RAMSES_GUEST_IP=192.168.51.10` for the primaries and fault adapter, and `PLANB_GUEST_IP=192.168.52.10` for the worker. A service listening only on the guest's `127.0.0.1` is not reachable from the host. The guests cannot reach each other's private addresses. A guest can reach programs on the host's loopback through its gateway (192.168.51.2 or 192.168.52.2), so do not run anything sensitive there during the lab.

QEMU accepts connections on a forwarded port even when nothing in the guest is listening. Judge health by the HTTP reply, never by a TCP connection.

With both guests and their Linux heartbeat agents running, stop the containers, worker and fault adapter before checking every forward with temporary listeners. The test pauses the heartbeats and verifies they answer again on each guest left running. With `--stop-ramses`, Ramses is left off and its enabled heartbeat unit returns on the next boot.

```sh
python -m qemu_lab.network_smoke
python -m qemu_lab.network_smoke --stop-ramses
```

The second form also stops the Ramses guest and checks that only its ports disappear. Start it again afterwards.

## Settings

| Variable | Use |
| --- | --- |
| `PLANB_QEMU_DIR` | Folder with the QEMU programs, when they are not on `PATH` |
| `PLANB_LAB_DIR` | Where disks and keys are kept. Default: `.lab/` in the repository |
| `PLANB_ACCEL` | QEMU accelerator. Default: `kvm` when available, otherwise `tcg` |

Disks, the generated SSH key and logs stay in `.lab/`, which Git ignores. Guests accept only that key and have no password.

## Problems

- **A guest does not start:** the error includes QEMU's message, also saved in `.lab/<guest>/qemu.log`.
- **`wait` times out:** read `.lab/<guest>/serial.log` for the boot output.
- **Ports in use:** the error lists them. Find the program with `ss -ltnp` on Linux or `netstat -ano` on Windows and stop it. The local Compose fixture uses 9000–9004, so run `docker compose --profile local down` first.
- **`heartbeat no answer` while the VM runs:** the guest may still be booting. Otherwise run `python -m qemu_lab.lab ssh ramses sudo journalctl -u planb-heartbeat`.
- **Connection accepted, then closed or reset:** the guest is up, but nothing is listening on its address at that port.

## Tests

```sh
python -m pytest -q tests/test_qemu_lab.py tests/test_qemu_network_smoke.py tests/test_qemu_internet_drill.py tests/test_qemu_internet_auto_drill.py
```

These need no VM.

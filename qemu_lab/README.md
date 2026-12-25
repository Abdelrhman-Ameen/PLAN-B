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
- **Ports in use:** the error lists them. Stop the program using them, or change `guests.yaml`.

## Tests

```sh
python -m pytest -q tests/test_qemu_lab.py
```

These need no VM.

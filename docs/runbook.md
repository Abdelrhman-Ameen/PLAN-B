# Two-guest operator runbook

This takes you from an empty lab to a full Ramses outage, recovery and cleanup. Run the steps in order.

You cut the power to Ramses, raise the recovery budget and approve each return. The Monitor, Controller and Gateway do the rest.

Completed rehearsals are in the [rehearsal log](#rehearsal-log).

## What this lab can and cannot show

Both guests and Control share one physical host. Cutting the Ramses guest's power simulates losing that site. If the host fails, everything stops, so the lab says nothing about surviving a host failure. The services are HTTP stand-ins, not real telecom services.

## 1. Prepare the host

You need:

- The [QEMU prerequisites](../qemu_lab/README.md#prerequisites), Git and `curl`.
- Free RAM for two 3072 MiB guests, and about 10 GB of disk.
- Internet access for the first build.
- A Bash shell. On Windows, use Git Bash and set `PLANB_QEMU_DIR`.

Run every command from the repository root with your Python environment active.

```sh
python -m pip install pyyaml fastapi uvicorn httpx
git fetch origin
```

Control is read from the `orchestrator` and `main` branches when it starts, so you do not need to check them out.

## 2. Boot the guests

Create them once. The first boot installs Docker and takes several minutes.

```sh
python -m qemu_lab.lab fetch
python -m qemu_lab.lab create ramses backup
```

Start them and wait until they are ready:

```sh
python -m qemu_lab.lab start ramses backup
python -m qemu_lab.lab wait ramses backup
```

On a small host, start them separately with less RAM, for example `start ramses --ram-mib 1024` and `start backup --ram-mib 2048`. The setting lasts for one boot, so repeat it every time you start a guest, including in step 7.

## 3. Prepare the image and services

```sh
python -m qemu_lab.deploy ramses backup
```

This builds `planb/demo:v1` in both guests, then starts the four primaries, the fault adapter and the backup worker. Confirm that the image is cached in the backup guest, because recovery never downloads it:

```sh
python -m qemu_lab.lab ssh backup docker image ls planb/demo:v1
```

You should see one image. To search for or pull other images, see the [image guide](https://github.com/Abdelrhman-Ameen/PLAN-B/blob/docker/docs/docker.md).

## 4. Start Control and check health

In a second terminal, from the repository root, start the Controller, Gateway and Monitor, and leave them running:

```sh
python -m qemu_lab.control
```

Wait for `Control is ready`. Do not start it before the primaries are up, or the Monitor reports an outage.

Back in the first terminal, check everything before the drill:

```sh
python -m qemu_lab.lab status ramses backup
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8080/app/$service; echo; done
curl -sS http://127.0.0.1:8000/budget; echo
curl -sS http://127.0.0.1:8001/alerts; echo
python -m qemu_lab.lab ssh backup docker ps --all --filter label=planb.worker=docker
```

Continue only if:

- Both guests show `vm running, heartbeat ok`.
- The four client URLs on port 8080 return Voice, Internet, SMS and USSD, each with `"role":"primary"`.
- The budget is 1 CPU and 1024 MiB, with nothing reserved or queued.
- There are no alerts, except possibly `SLOW_RESPONSE`, which is only a warning.
- No backup container is listed.

## 5. Cut the power to Ramses

```sh
python -m qemu_lab.lab stop ramses --force
python -m qemu_lab.lab status ramses backup
```

Ramses should be `off` and Backup still `running, heartbeat ok`. After about 20 seconds, check what the Monitor saw:

```sh
sleep 20
curl -sS http://127.0.0.1:8001/alerts; echo
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8001/services/$service; echo; done
```

Expect one `SITE_UNREACHABLE` alert for `ramses`, and one incident per service with `"accepted":true`. If they are not there yet, wait a few seconds and repeat.

## 6. Recover within the capacity limit

The Controller collects incidents for 5 seconds, then starts as many as fit, in priority order. Allow up to 30 seconds for each backup to start. Check progress with:

```sh
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8000/services/$service; echo; done
```

**Default budget:** Voice becomes `ready`. The others stay `queued`.

Raise the budget to start Internet:

```sh
curl -sS -X PUT http://127.0.0.1:8000/budget -H "Content-Type: application/json" -d '{"cpu":2,"ram_mib":2048}'; echo
```

When Internet is `ready`, raise it again to start SMS and USSD:

```sh
curl -sS -X PUT http://127.0.0.1:8000/budget -H "Content-Type: application/json" -d '{"cpu":4,"ram_mib":2048}'; echo
```

When all four are `ready`, check the same client URLs as before:

```sh
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8080/app/$service; echo; done
```

Each should now return its own service with `"role":"backup"`.

If a service shows `failed`, read its `error` field and see [Problems](#problems). Its capacity stays reserved until step 8.

## 7. Restore Ramses

```sh
python -m qemu_lab.lab start ramses
python -m qemu_lab.lab wait ramses
python -m qemu_lab.deploy ramses --skip-build
```

The last command is needed because the primaries do not start at boot. Clients stay on the backups until you approve the return, so there is no rush.

## 8. Approve the return and clean up

A service can return after five healthy checks in a row. Repeat this until all four show `"return_eligible":true`:

```sh
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8001/services/$service; echo; done
```

Approve each return. The Gateway moves the clients first, then the Controller removes the backup and frees its capacity:

```sh
for service in voice internet sms ussd; do curl -sS -w ' %{http_code}\n' -X POST http://127.0.0.1:8080/rearm/$service; done
```

Each should return 200 with `"role":"primary"`. Then confirm that nothing is left over:

```sh
for service in voice internet sms ussd; do curl -sS http://127.0.0.1:8080/app/$service; echo; done
curl -sS http://127.0.0.1:8000/budget; echo
curl -sS http://127.0.0.1:8001/alerts; echo
python -m qemu_lab.lab ssh backup docker ps --all --filter label=planb.worker=docker
```

All four clients are on their primaries, nothing is reserved or queued, `SITE_UNREACHABLE` is gone, and no backup container is listed.

**Stop Control first,** with `Ctrl+C` in its terminal. Otherwise the Monitor treats the shutdown as a new outage. Then shut the guests down:

```sh
python -m qemu_lab.lab stop ramses backup
python -m qemu_lab.lab status ramses backup
```

Their disks are kept for next time. After the next boot, start again from step 3 with `--skip-build`.

**To return to an empty lab,** delete both guests. This erases everything on their disks:

```sh
python -m qemu_lab.lab destroy ramses backup --yes
```

## Problems

| What you see | What to do |
| --- | --- |
| `Host ports already in use` | The message lists the ports. Find the program with `ss -ltnp` (Linux) or `netstat -ano` (Windows) and stop it. |
| Ports 9000 to 9004 in use | Usually the local Compose fixture: run `docker compose --profile local down`. |
| Port 9101 in use | Usually the manual Voice demo: run `docker stop planb-voice-demo`. |
| `Another drill or Control is already running` | Only one can run at a time. Stop the other one, or wait for it to finish. |
| `Stop the program using port 8000` (or 8001, 8080) | Another program uses that port, such as a Controller started by hand. Stop it first. |
| A connection opens, then closes with no reply | The guest is up but that service is not running. Run `deploy` again for that guest. |
| `heartbeat no answer` on a running guest | It may still be booting. Otherwise read `python -m qemu_lab.lab ssh backup sudo journalctl -u planb-heartbeat`. |
| A service is `failed` | Read the worker's log: `python -m qemu_lab.lab ssh backup sudo journalctl -u planb-worker -n 50`. |
| A return gives 503 | The Controller may still be finishing. Wait a few seconds, then check `http://127.0.0.1:8000/services/<service>`. If it shows `primary` with no incident, the return is done, so continue. Otherwise approve it again. |
| A return gives 409 | Make the same check first, because a finished return also gives 409 if you repeat it. If the return is not done, wait for `"return_eligible":true` and approve it again. |
| Control stopped during the drill | Its state is only in memory. Follow [Recover from a lost Control](#recover-from-a-lost-control). |
| `wait` times out | Read `.lab/<guest>/serial.log`. Without KVM, the first boot is much slower. |

### Recover from a lost Control

With Control stopped, restore Ramses (step 7) and check that all four primaries answer:

```sh
for port in 9001 9002 9003 9004; do curl -sS -m 3 http://127.0.0.1:$port/health; echo; done
```

Then remove every recovery container from the backup guest. This is a shortcut for a lost Control only, because it skips the incident check that a normal return makes:

```sh
python -m qemu_lab.lab ssh backup "docker ps --all --quiet --filter label=planb.worker=docker | xargs -r docker rm --force"
```

Start Control again with step 4.

## Rehearsal log

Add an entry for each rehearsal. **No teammate has repeated the drill yet.** The full outage evidence belongs to [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16).

### 26 December 2026: author rehearsal

- **Operator:** the QEMU track's author, with Claude Code running the commands in this file.
- **Host:** Windows 10, QEMU in software emulation (no KVM).
- **Guests:** both deleted and created again first. Ramses had 1024 MiB and Backup 2048 MiB, less than the standard 3072 MiB.
- **Versions:** Docker track `bf1401e`, Controller `a787597`, Monitor and Gateway `f757700`.

| Step | Result |
| --- | --- |
| 2. Boot the guests | Ready after 4 min 21 s, including first-boot setup |
| 3. Prepare the image and services | 1 min 5 s, image cached in Backup |
| 4. Start Control and check health | Four primaries, nothing reserved, no alerts, no backups |
| 5. Cut the power to Ramses | One `SITE_UNREACHABLE` alert and four accepted incidents. Backup stayed up |
| 6. Budget 1 CPU, 1024 MiB | Voice ready 7.3 s after it started. The others stayed queued |
| 6. Budget 2 CPU, 2048 MiB | Internet ready after 6.9 s |
| 6. Budget 4 CPU, 2048 MiB | SMS and USSD ready after 6.7 s and 6.9 s. All four client URLs served backups |
| 7. Restore Ramses | About 1 min. Clients stayed on the backups |
| 8. Approve the return | Four returns, all 200, 8 s in total. Nothing reserved, no backup left |
| 8. Shut down | Control stopped with its ports free, both guests off |

**Differences from the text:** step 5 then said to wait 10 seconds, which was too short, so the check was repeated a few seconds later. The text now says 20.

**Also checked:** deleting both guests, a busy port 9002, a second Control refused while the first ran, stopping Control with `Ctrl+C`, and the lost-Control cleanup with one leftover backup.

**Not seen:** a 503 from an approved return. That advice comes from reading the code.

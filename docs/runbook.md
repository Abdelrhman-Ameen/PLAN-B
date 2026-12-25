# Two-guest operator runbook

This takes you from an empty lab to a full Ramses outage, recovery and cleanup. Run the steps in order.

**Draft.** The Monitor and Gateway do not exist yet, so some steps use manual stand-ins:

| Step | Now | Final version needs |
| --- | --- | --- |
| Detect the outage | You send the incidents (step 5) | Monitor, [#5](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/5) |
| Clients keep one URL | You check backup ports directly (step 6) | Gateway, [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) |
| Approve the return, then free capacity | You release the backups directly (step 8) | Gateway, [#9](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/9) |
| Rehearsal log | Not recorded | Full outage drill, [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16) |

The steps below were followed once, from clean guest disks, on 25 December 2026. That was a check of this draft by its author's tooling on one Windows host without KVM and with reduced guest RAM. It is not the team rehearsal, and nobody else has repeated it yet.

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

Until all tracks are merged into `main`, the Controller needs its own checkout next to this one:

```sh
git worktree add --detach ../PLAN-B-control origin/orchestrator
```

If that folder already exists, update it with `git -C ../PLAN-B-control checkout --detach origin/orchestrator`.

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

In a second terminal, from the repository root, start the Controller and leave it running:

```sh
cd ../PLAN-B-control && python -m orchestrator.api
```

Back in the first terminal, check everything before the drill:

```sh
python -m qemu_lab.lab status ramses backup
for port in 9000 9001 9002 9003 9004 9100; do curl -sS -m 3 http://127.0.0.1:$port/health; echo; done
curl -sS http://127.0.0.1:8000/budget; echo
python -m qemu_lab.lab ssh backup docker ps --all --filter label=planb.worker=docker
```

Continue only if:

- Both guests show `vm running, heartbeat ok`.
- Ports 9001 to 9004 return Voice, Internet, SMS and USSD, each with `"role": "primary"`.
- Ports 9000 and 9100 return `ramses` and `backup`.
- The budget is 1 CPU and 1024 MiB, with nothing reserved or queued.
- No backup container is listed.

## 5. Cut the power to Ramses

```sh
python -m qemu_lab.lab stop ramses --force
python -m qemu_lab.lab status ramses backup
```

Ramses should be `off` and Backup still `running, heartbeat ok`. Ports 9000 to 9004 no longer answer.

**Stand-in for the Monitor:** send one incident per service. The files keep the incident IDs, which you need for cleanup.

```sh
mkdir -p .lab/incidents
for service in ussd sms internet voice; do
  id=$(python -c "import uuid; print(uuid.uuid4())")
  echo "{\"incident_id\":\"$id\",\"service_id\":\"$service\"}" > .lab/incidents/$service.json
  curl -sS -X POST http://127.0.0.1:8000/incidents -H "Content-Type: application/json" -d @.lab/incidents/$service.json; echo
done
```

They are sent lowest priority first on purpose, to show that the Controller reorders them.

## 6. Recover within the capacity limit

The Controller collects incidents for 5 seconds, then starts as many as fit. Allow up to 30 seconds for each backup to start. Check progress with:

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

When all four are `ready`, check the backups:

```sh
for port in 9101 9102 9103 9104; do curl -sS -m 3 http://127.0.0.1:$port/health; echo; done
```

Each should return its own service with `"role": "backup"`.

If a service shows `failed`, read its `error` field and see [Problems](#problems). Its capacity stays reserved until cleanup.

## 7. Restore Ramses

```sh
python -m qemu_lab.lab start ramses
python -m qemu_lab.lab wait ramses
python -m qemu_lab.deploy ramses --skip-build
```

The last command is needed because the primaries do not start at boot. Then check that all four are healthy five times in a row:

```sh
for check in 1 2 3 4 5; do
  for port in 9001 9002 9003 9004; do curl -sS -m 3 http://127.0.0.1:$port/health; echo; done
  sleep 2
done
```

Do not continue until every reply shows `"role": "primary"`. The backups are still serving, so there is no rush.

## 8. Return and clean up

**Stand-in for the approved return:** the Controller frees capacity only after the Gateway confirms the primary route, so `POST /reset` returns an error for now. Instead, stop the Controller with `Ctrl+C` in its terminal, which clears its in-memory state, and release each backup with its original incident:

```sh
for service in voice internet sms ussd; do
  curl -sS -o /dev/null -w "$service %{http_code}\n" -X POST http://127.0.0.1:8101/release -H "Content-Type: application/json" -d @.lab/incidents/$service.json
done
python -m qemu_lab.lab ssh backup docker ps --all --filter label=planb.worker=docker
```

Each release should return 204, and no backup container should be listed. It is safe to repeat.

Shut the guests down:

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
| Port 8000 in use | Another Controller is running. Stop it before starting a new one. |
| A connection opens, then closes with no reply | The guest is up but that service is not running. Run `deploy` again for that guest. |
| `heartbeat no answer` on a running guest | It may still be booting. Otherwise read `python -m qemu_lab.lab ssh backup sudo journalctl -u planb-heartbeat`. |
| A service is `failed` | Read the worker's log: `python -m qemu_lab.lab ssh backup sudo journalctl -u planb-worker -n 50`. |
| Release returns 409 | The backup belongs to a different incident. Use its original file from `.lab/incidents`. |
| Incident files are lost and a backup remains | Restart from step 2 with a clean backup guest: stop it, `destroy backup --yes`, then `create backup`. |
| `wait` times out | Read `.lab/<guest>/serial.log`. Without KVM, the first boot is much slower. |

## Rehearsal log

Not recorded yet. It waits for the full outage drill in [#16](https://github.com/Abdelrhman-Ameen/PLAN-B/issues/16). Each entry should give the date, operator, host, guest sizes, commit of each track, result of each step, and anything that differed from this runbook.

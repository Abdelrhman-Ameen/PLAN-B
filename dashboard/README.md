# Ramses Operations Dashboard

The Operations Dashboard displays live service states, Gateway routes, backup CPU/RAM reservations, the recovery queue, and active Monitor alerts on one screen, and sends confirmed stop requests to the Ramses lab fault adapter.

## Fixture mode (no VMs or Docker required)

Start the dashboard with in-memory fixture data and open `http://127.0.0.1:8090` in a browser:

```sh
python -m dashboard.api --fixture
```

In fixture mode:
- All four services (`voice`, `internet`, `sms`, `ussd`) appear on `primary`.
- Clicking **Stop Primary** opens a **Confirm / Cancel** dialog.
- Clicking **Cancel** closes the dialog and sends no request.
- Clicking **Confirm Stop** stops only the selected service and refreshes until its status moves through `queued`, `starting`, and `ready` (`backup`).

## Live mode and smoke check

1. Start the lab host services and guest fault adapter:
   - Controller on `http://127.0.0.1:8000` (`python -m orchestrator.api`)
   - Monitor on `http://127.0.0.1:8001` (`python -m monitor.api`)
   - Gateway on `http://127.0.0.1:8080` (`python -m gateway.api`)
   - Ramses fault adapter forwarded to `http://127.0.0.1:8103`
2. Start the dashboard in live mode:

```sh
python -m dashboard.api
```

3. Open `http://127.0.0.1:8090` and verify:
   - All four services (`voice`, `internet`, `sms`, `ussd`), active routes, CPU/RAM budget, queue, and Monitor alerts load without errors.
   - Clicking **Stop VOICE Primary** → **Cancel** sends no request and leaves Voice unchanged.
   - Clicking **Stop VOICE Primary** → **Confirm Stop** calls `POST http://127.0.0.1:8103/lab/stop/voice` only, refreshes automatically until Voice changes state, and leaves Internet, SMS, and USSD unaffected.
   - Stopping any backend service (for example the fault adapter or Monitor) surfaces a clear error banner in the UI without crashing the dashboard.

## Return to Ramses

Run the dashboard on the QEMU lab host with the same `PLANB_LAB_DIR` and SSH access as the guest tools. Keep it on loopback. The dashboard can start the selected primary inside the Ramses VM. The VM itself must be running.

1. On a recovered service select **Return to Ramses & release backup**. For a queued service select **Cancel queue & restore**. Review the service name and select **Confirm Return**. Cancel sends no request.
2. Follow progress on the card as the primary starts and the Monitor collects five consecutive healthy samples. Only the Gateway can approve the route change. The Controller releases the selected reservation or removes the pending incident. Other queued services may immediately use the freed capacity.
3. Check the verified primary route and the client URL. If verification fails, check VM 1, Control and the Gateway before retrying. The dashboard never directly deletes backup containers.

The return endpoint accepts a confirmed request with the specific incident ID and returns HTTP 202 while work continues. Refresh reads current status without changing capacity or approving a return. The dashboard reuses connections, fetches status in parallel and waits for each refresh to finish before starting the next poll. Fixture mode simulates the return without touching the lab.

## Tests

```sh
python -m pytest -v tests/dashboard
```

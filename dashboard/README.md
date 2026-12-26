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

## Tests

```sh
python -m pytest -v tests/dashboard
```

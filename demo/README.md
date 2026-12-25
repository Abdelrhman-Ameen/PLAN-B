# PLAN B HTTP demo

Build the stateless demo image from the repository root and keep the tag in the local Docker cache for offline recovery.

```sh
docker build -t planb/demo:v1 demo
```

Run the smoke test with Python 3.11 or later. It starts one container at a time on loopback, verifies its identity and resource limits, and stops only the container it started. If a demo is already running on one of ports 9000–9002 or 9101, free that port first.

```sh
python demo/smoke_test.py
```

Start and inspect a Voice backup manually.

```sh
docker run --detach --rm --pull=never --name planb-voice-demo --cpus=1 --memory=512m --publish 127.0.0.1:9101:8080 --env SERVICE_ID=voice --env ROLE=backup planb/demo:v1
docker inspect planb-voice-demo
curl -i http://127.0.0.1:9101/health
curl -i http://127.0.0.1:9101/
docker stop planb-voice-demo
```

In Windows PowerShell, use `curl.exe` for the HTTP commands. Both requests should return HTTP 200 and JSON with `service_id` set to `voice` and `role` set to `backup`. Docker removes this container when it stops and keeps the image cached.

To run a primary, use `ROLE=primary` and publish a separate loopback port. Set `SERVICE_ID` to `voice`, `internet`, `sms`, `ussd`, or `heartbeat`. Set `DEMO_MODE=slow` to delay the two endpoints by 700 ms or `DEMO_MODE=unavailable` to return HTTP 503. The default `DEMO_MODE=normal` serves both endpoints without a simulated delay.

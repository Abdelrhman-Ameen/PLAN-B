# Docker image preparation and offline recovery

Run these commands from the repository root with Docker Engine running. Image search and pull are available in the management menu.

```cmd
docker build --no-cache --pull=false -t planb/demo:v1 demo
docker image ls planb/demo:v1
python -m docker_worker.manage
```

| Menu option | What to enter | Result |
| --- | --- | --- |
| `2` Build image | Dockerfile path, repository name and tag | Builds the selected Dockerfile with the requested tag. For the demo, enter `demo/Dockerfile`, `planb/demo`, and `v1`. |
| `3` List images and containers | Nothing | Lists locally cached images and running containers. |
| `7` Search local images | `planb/demo`, then `v1` | Shows the matching repository tag and image ID from Docker Engine. This works offline. |
| `8` Search Docker Hub | `busybox` | Shows matching public repositories and star counts. The search requires registry access. |
| `9` Pull and verify an image | `busybox`, then `1.37.0-musl`, then `y` | Pulls the explicitly tagged image and verifies it with local image inspection. |

If a tag is missing, check it with the repository publisher before retrying. If Docker Hub is unreachable, use option `7` to check the cache. If Docker Hub reports a rate limit, retry after the quota resets or sign in to Docker before retrying.

## Successful pull transcript

The following lines were recorded through options `9` and `7`. Docker may return a different digest when the publisher updates a tag.

```text
Pull busybox:1.37.0-musl? [y/N] y
1.37.0-musl: Pulling from library/busybox
Digest: sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
Status: Downloaded newer image for busybox:1.37.0-musl
Verified locally: busybox:1.37.0-musl  sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
busybox:1.37.0-musl  sha256:ab3c17bffe320906cb217e1ef8d840a2c188a4a133b53216f6f10acb6360981d
```

## Run the cached Voice image

With port 9101 free, run the demo with `--pull=never` to require a cached image. Stop only the container started by this recipe.

```cmd
docker run --detach --rm --pull=never --name planb-voice-demo --cpus=1 --memory=512m --publish 127.0.0.1:9101:8080 --env SERVICE_ID=voice --env ROLE=backup planb/demo:v1
curl.exe -i http://127.0.0.1:9101/health
curl.exe -i http://127.0.0.1:9101/
docker stop planb-voice-demo
```

Both URLs should return HTTP 200 and `{"service_id":"voice","role":"backup"}`. Docker removes the test container on stop and retains the image for later recovery.

## Verify the registry failure and worker recovery

```cmd
python -m pytest -q tests/test_docker_images.py tests/test_docker_manage.py tests/test_docker_worker.py
```

The tests simulate an unreachable registry, a timeout, a missing tag and a rate limit. Offline local search still returns the cached image ID. For an actual worker run, follow the [worker recipe](../docker_worker/README.md) and send the same incident to `/recover` and `/release`. The recovery worker inspects the local tag and starts it with `--pull=never`.

In the live verification, the registry commands were simulated as unavailable while local image lookup and worker recovery used Docker Engine. The existing demo was using port 9101, so the verification used 19101. The default worker inventory uses 9101.

```text
Could not reach the registry. Check your network connection or use the local image cache.
planb/demo:v1  sha256:744c652572969c7192eb117de2e7ce0f5d24890d63c2516e0b4916555365b4b7
Cached recovery: ready at http://127.0.0.1:19101
/health: HTTP 200 {"service_id": "voice", "role": "backup"}
/: HTTP 200 {"service_id": "voice", "role": "backup"}
Release: 204
```

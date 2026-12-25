import re
import subprocess
from pathlib import Path


COMPOSE = ("compose", "-f", str(Path(__file__).resolve().parents[1] / "compose.yaml"), "-p", "ramses")
PRIMARIES = ("voice", "internet", "sms", "ussd")
IMAGE_NAME = re.compile(r"[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*")
IMAGE_TAG = re.compile(r"[\w][\w.-]{0,127}", re.ASCII)


def run_docker(*args, capture=False, timeout=None):
    result = subprocess.run(
        ["docker", *args], check=True, capture_output=capture, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    return result.stdout.strip() if capture else None


def confirm(message):
    return input(f"{message} [y/N] ").strip().lower() in ("y", "yes")


def prompt_dockerfile_path():
    path = Path(input("Dockerfile path: ").strip())
    try:
        return path.expanduser().resolve()
    except RuntimeError as exc:
        raise ValueError(f"Cannot resolve Dockerfile path '{path}'. Check the path and try again.") from exc


def write_dockerfile():
    path = prompt_dockerfile_path()
    if not path.parent.is_dir() or (path.exists() and not path.is_file()):
        raise ValueError("Choose a file in an existing directory.")
    print("Enter Dockerfile contents. Enter END on its own line to finish.")
    lines = []
    while (line := input()) != "END":
        lines.append(line)
    if not any(line.strip() for line in lines):
        raise ValueError("Dockerfile contents cannot be empty.")
    if confirm(f"Write to {path}?"):
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"Wrote {path}.")
    else:
        print("Write cancelled.")


def build_image():
    path = prompt_dockerfile_path()
    if not path.is_file():
        raise ValueError("Dockerfile does not exist or is not a file.")
    reference = prompt_image_reference()
    run_docker("build", "--file", str(path), "--tag", reference, str(path.parent))


def list_docker():
    run_docker("image", "ls")
    run_docker("container", "ls")


def prompt_image_reference():
    name = input("Image name: ").strip()
    tag = input("Image tag: ").strip()
    if not IMAGE_NAME.fullmatch(name) or not IMAGE_TAG.fullmatch(tag):
        raise ValueError("Invalid image name or tag. Use a repository name and an explicit tag such as planb/demo and v1.")
    return f"{name}:{tag}"


def search_local_images():
    reference = prompt_image_reference()
    matches = run_docker(
        "image", "ls", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}\t{{.ID}}",
        reference, capture=True,
    )
    print(matches or f"No local image matches {reference}. Check the repository name and tag.")


def registry_command(*args, timeout):
    try:
        return run_docker(*args, capture=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print("The registry request timed out. Check the connection before retrying. Local image search is still available.")
    except subprocess.CalledProcessError as exc:
        error = (exc.stderr or exc.stdout or "").lower()
        if any(message in error for message in ("toomanyrequests", "rate limit", "429 too many requests")):
            print("Docker Hub rate limit reached. Wait for the quota to reset or sign in, then retry.")
        elif error.strip() == "503" or any(message in error for message in (
            "no such host", "connection refused", "connection reset", "timed out", "timeout",
            "network is unreachable", "no route to host", "service unavailable", "unexpected eof",
            "tls handshake", "502 bad gateway", "http 503", "status code: 503", "504 gateway timeout",
        )):
            print("Could not reach the registry. Check your network connection or use the local image cache.")
        elif args[0] == "pull" and any(message in error for message in ("manifest unknown", "not found")):
            print(f"Image or tag {args[1]} was not found. Verify the repository and tag before retrying.")
        elif any(message in error for message in ("denied", "unauthorized")):
            print("Registry access denied. Check the repository name and sign-in permissions.")
        else:
            print(f"Docker {args[0]} failed (exit status {exc.returncode}). Check the image name and registry status.")
    return None


def search_docker_hub():
    name = input("Docker Hub repository name: ").strip()
    if not IMAGE_NAME.fullmatch(name):
        raise ValueError("Enter a Docker Hub repository name to search.")
    matches = registry_command("search", "--format", "{{.Name}}\t{{.StarCount}}", name, timeout=20)
    if matches is not None:
        print(matches or f"No Docker Hub repositories match {name}.")


def pull_image():
    reference = prompt_image_reference()
    if not confirm(f"Pull {reference}?"):
        print("Pull cancelled.")
        return
    output = registry_command("pull", reference, timeout=180)
    if output is None:
        return
    if output:
        print(output)
    try:
        image_id = run_docker("image", "inspect", "--format", "{{.Id}}", reference, capture=True)
    except subprocess.CalledProcessError:
        print(f"Pull completed, but {reference} could not be verified in the local image cache.")
        return
    print(f"Verified locally: {reference}\t{image_id}")


def primary_action(action):
    service = input("Ramses primary (voice/internet/sms/ussd): ").strip().lower()
    if service not in PRIMARIES:
        raise ValueError("Choose voice, internet, sms or ussd. Only Ramses primaries can be controlled here.")
    if action == "stop" and not confirm(f"Stop the Ramses {service} primary?"):
        print("Stop cancelled.")
        return
    run_docker(*COMPOSE, action, service)


def clean_ramses():
    if confirm("Stop and remove the Ramses Compose project?"):
        run_docker(*COMPOSE, "--profile", "local", "down")
    else:
        print("Cleanup cancelled.")


def main():
    actions = {
        "1": write_dockerfile,
        "2": build_image,
        "3": list_docker,
        "4": lambda: primary_action("stop"),
        "5": lambda: primary_action("restart"),
        "6": clean_ramses,
        "7": search_local_images,
        "8": search_docker_hub,
        "9": pull_image,
    }
    while True:
        print("\n1. Write Dockerfile\n2. Build image\n3. List images and containers"
              "\n4. Stop a primary\n5. Restart a primary\n6. Clean up Ramses"
              "\n7. Search local images\n8. Search Docker Hub\n9. Pull and verify an image\n0. Exit")
        try:
            choice = input("Choose an action: ").strip()
            if choice == "0":
                return
            if choice not in actions:
                print("Choose a listed action.")
                continue
            actions[choice]()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            return
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"Action failed: {exc}")


if __name__ == "__main__":
    main()

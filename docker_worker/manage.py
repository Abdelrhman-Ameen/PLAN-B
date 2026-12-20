import re
import subprocess
from pathlib import Path


COMPOSE = ("compose", "-f", str(Path(__file__).resolve().parents[1] / "compose.yaml"), "-p", "ramses")
PRIMARIES = ("voice", "internet")
IMAGE_NAME = re.compile(r"[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*")
IMAGE_TAG = re.compile(r"[\w][\w.-]{0,127}", re.ASCII)


def run_docker(*args):
    subprocess.run(["docker", *args], check=True)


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
    name = input("Image name: ").strip()
    tag = input("Image tag: ").strip()
    if not IMAGE_NAME.fullmatch(name) or not IMAGE_TAG.fullmatch(tag):
        raise ValueError("Invalid image name or tag. Use a repository name and a tag such as planb/demo and v1.")
    run_docker("build", "--file", str(path), "--tag", f"{name}:{tag}", str(path.parent))


def list_docker():
    run_docker("image", "ls")
    run_docker("container", "ls")


def primary_action(action):
    service = input("Ramses primary (voice/internet): ").strip().lower()
    if service not in PRIMARIES:
        raise ValueError("Choose voice or internet. Only Ramses primaries can be controlled here.")
    if action == "stop" and not confirm(f"Stop the Ramses {service} primary?"):
        print("Stop cancelled.")
        return
    run_docker(*COMPOSE, action, service)


def clean_ramses():
    if confirm("Stop and remove the Ramses Compose project?"):
        run_docker(*COMPOSE, "down")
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
    }
    while True:
        print("\n1. Write Dockerfile\n2. Build image\n3. List images and containers"
              "\n4. Stop a primary\n5. Restart a primary\n6. Clean up Ramses\n0. Exit")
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

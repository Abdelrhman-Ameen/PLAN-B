"""Inspect the running Controller or change its recovery budget."""

import argparse
import json

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("budget")
    status = commands.add_parser("status")
    status.add_argument("service_id", choices=("voice", "internet", "sms", "ussd"))
    set_budget = commands.add_parser("set-budget")
    set_budget.add_argument("cpu", type=int)
    set_budget.add_argument("ram_mib", type=int)
    args = parser.parse_args()

    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False) as client:
        try:
            if args.command == "status":
                response = client.get(f"/services/{args.service_id}")
            elif args.command == "set-budget":
                response = client.put("/budget", json={"cpu": args.cpu, "ram_mib": args.ram_mib})
            else:
                response = client.get("/budget")
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            parser.exit(1, f"Controller returned {exc.response.status_code}: {exc.response.text}\n")
        except httpx.RequestError:
            parser.exit(1, "Could not reach the Controller on port 8000.\n")
        print(json.dumps(response.json(), indent=2))


if __name__ == "__main__":
    main()

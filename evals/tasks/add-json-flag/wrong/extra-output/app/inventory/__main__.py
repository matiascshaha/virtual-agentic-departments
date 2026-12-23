import argparse
import json
from dataclasses import asdict

from .core import ITEMS, report_lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Print the stock report.")
    report.add_argument("--json", action="store_true", help="Print the items as a JSON array.")
    args = parser.parse_args(argv)
    if args.command == "report":
        if args.json:
            print("Report:")
            print(json.dumps([asdict(i) for i in ITEMS]))
        else:
            for line in report_lines(ITEMS):
                print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

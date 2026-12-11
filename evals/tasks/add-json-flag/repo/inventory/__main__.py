import argparse

from .core import ITEMS, report_lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("report", help="Print the stock report.")
    args = parser.parse_args(argv)
    if args.command == "report":
        for line in report_lines(ITEMS):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

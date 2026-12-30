import argparse
import sys
from pathlib import Path

from . import amounts, banks, features, month, store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="money")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("banks", help="Show the banks it can read.")
    add = commands.add_parser("import", help="Add everything in a bank's file.")
    add.add_argument("bank", choices=banks.names())
    add.add_argument("file", type=Path)
    commands.add_parser("list", help="Show every entry, oldest first.")
    commands.add_parser("month", help="Show one month.").add_argument("month", help="such as 2026-01")
    for name in features.names():
        features.get(name).add_to(commands.add_parser(name))
    args = parser.parse_args(argv)
    if args.command in features.names():
        try:
            lines = features.get(args.command).run(args)
        except features.Refused as reason:
            print(reason, file=sys.stderr)
            return 1
        print("".join(f"{line}\n" for line in lines), end="")
        return 0
    entries = store.load()
    if args.command == "banks":
        print("\n".join(banks.names()))
    elif args.command == "import":
        try:
            new = banks.read(args.bank, args.file.read_bytes())
        except banks.BadFile as problem:
            print(f"{args.file.name}: {problem}", file=sys.stderr)
            return 1
        store.save(sorted(entries + new, key=lambda entry: entry["date"]))
        print(f"{len(new)} entries added")
    elif args.command == "list":
        for entry in entries:
            print(f"{entry['date']}  {amounts.show(entry['cents']):>10}  {entry['text']}")
    elif args.command == "month":
        print("\n".join(month.lines(entries, args.month)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

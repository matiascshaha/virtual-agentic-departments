import argparse
import sys

from . import clock, day, store


def keep_open(data: dict, date: str) -> None:
    print(day.show(data, date))
    for line in sys.stdin:
        if line.strip() == "q":
            return
        day.finish(data, date)
        store.save(data)
        print(day.show(data, date))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next", help="Show the step you are at.")
    commands.add_parser("ate", help="Finish a meal, and show the next step.")
    commands.add_parser("done", help="Finish any other step, and show the next one.")
    commands.add_parser("open", help="Keep it open: Enter finishes the step you are at, q closes it.")
    commands.add_parser("total", help="Show the calories you ate today.")
    commands.add_parser("history", help="Show each day with its steps done and its calories.")
    args = parser.parse_args(argv)
    data, date = store.load(), clock.today()
    if args.command == "next":
        print(day.show(data, date))
    elif args.command in ("ate", "done"):
        right = day.command_for(data, date)
        if right not in (None, args.command):
            print(f"error: finish this step with `{right}`: {day.show(data, date)}", file=sys.stderr)
            return 2
        day.finish(data, date)
        store.save(data)
        print(day.show(data, date))
    elif args.command == "open":
        keep_open(data, date)
    elif args.command == "total":
        print(f"{day.calories(data, date)} kcal")
    elif args.command == "history":
        for past in sorted(data["days"]):
            print(f"{past}  {len(day.steps_done(data, past))} steps  {day.calories(data, past)} kcal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import argparse
import sys

from . import clock, day, store


def keep_open() -> None:
    shown = clock.today()
    print(day.show(store.load(), shown))
    for line in sys.stdin:
        if line.strip() == "q":
            return
        data = store.load()
        if day.current(data, shown) is None:
            shown = clock.today()
        else:
            day.finish(data, shown)
            store.save(data)
        print(day.show(data, shown))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next", help="Show the step you are at.")
    commands.add_parser("done", help="Finish that step, and show the next one.")
    commands.add_parser("open", help="Keep it open: Enter finishes the step you are at, q closes it.")
    commands.add_parser("total", help="Show the calories you ate today.")
    commands.add_parser("history", help="Show each day with its steps done and its calories.")
    args = parser.parse_args(argv)
    data, date = store.load(), clock.today()
    if args.command == "next":
        print(day.show(data, date))
    elif args.command == "done":
        day.finish(data, date)
        store.save(data)
        print(day.show(data, date))
    elif args.command == "open":
        keep_open()
    elif args.command == "total":
        print(f"{day.calories(data, date)} kcal")
    elif args.command == "history":
        for past in sorted(data["days"]):
            print(f"{past}  {len(day.steps_done(data, past))} steps  {day.calories(data, past)} kcal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

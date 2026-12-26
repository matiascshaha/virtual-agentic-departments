import argparse
import sys

from . import clock, day, plan, store


def keep_open(data: dict, date: str) -> None:
    print(day.show(data, date))
    for line in sys.stdin:
        if line.strip() == "q":
            return
        data = store.load()  # another command can have changed it meanwhile
        day.finish(data, date)
        store.save(data)
        print(day.show(data, date))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="daily")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next", help="Show the step you are at.")
    commands.add_parser("done", help="Finish that step, and show the next one.")
    commands.add_parser("open", help="Keep it open: Enter finishes the step you are at, q closes it.")
    commands.add_parser("total", help="Show the calories you ate today.")
    commands.add_parser("history", help="Show each day with its steps done and its calories.")
    meals = commands.add_parser("meals", help="Show your meals, or change one.").add_subparsers(dest="action")
    change = meals.add_parser("set", help="Change a meal from now on.")
    change.add_argument("meal")
    change.add_argument("name")
    change.add_argument("kcal")
    args = parser.parse_args(argv)
    data, date = store.load(), clock.today()
    if args.command == "next":
        print(day.show(data, date))
    elif args.command == "done":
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
    elif args.command == "meals" and args.action == "set":
        if problem := plan.problem_with(data, args.meal, args.kcal):
            print(f"error: {problem}", file=sys.stderr)
            return 2
        data["meals"][args.meal] = {"name": args.name, "kcal": int(args.kcal)}
        store.save(data)
        print(plan.line(data, args.meal))
    elif args.command == "meals":
        for meal in plan.in_order(data):
            print(plan.line(data, meal))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

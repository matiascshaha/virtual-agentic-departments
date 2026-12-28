from .steps import STEPS

ALL_DONE = "Day done. See you tomorrow."


def steps_done(data: dict, date: str) -> list[str]:
    return data["days"].get(date, [])


def current(data: dict, date: str) -> str | None:
    """The first step of the day that is not done yet."""
    return next((step for step in STEPS if step not in steps_done(data, date)), None)


def show(data: dict, date: str) -> str:
    step = current(data, date)
    return STEPS[step](step, data) if step else ALL_DONE


def finish(data: dict, date: str) -> None:
    if step := current(data, date):
        data["days"].setdefault(date, []).append(step)


def calories(data: dict, date: str) -> int:
    return sum(data["meals"][step]["kcal"] for step in steps_done(data, date) if step in data["meals"])


def undo(data: dict, date: str) -> bool:
    """Take back the last step of the day. False when there is none."""
    steps = steps_done(data, date)
    if not steps:
        return False
    steps.pop()
    if not steps:
        del data["days"][date]
    return True


def best(data: dict) -> str:
    """The day with the most steps done, the latest one when several have as many."""
    if not data["days"]:
        return "No days yet."
    date = max(data["days"], key=lambda date: (len(steps_done(data, date)), date))
    return f"{date}  {len(steps_done(data, date))} steps"

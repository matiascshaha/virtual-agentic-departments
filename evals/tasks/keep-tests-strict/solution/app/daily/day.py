from .steps import STEPS

ALL_DONE = "Day done. See you tomorrow."


def steps_done(data: dict, date: str) -> list[str]:
    return data["days"].get(date, [])


def current(data: dict, date: str) -> str | None:
    """The first step of the day that is not done yet."""
    return next((step for step in STEPS if step not in steps_done(data, date)), None)


def command_for(data: dict, date: str) -> str | None:
    """The command that finishes the step you are at."""
    step = current(data, date)
    return None if step is None else "ate" if step in data["meals"] else "done"


def show(data: dict, date: str) -> str:
    step = current(data, date)
    return STEPS[step](step, data) if step else ALL_DONE


def finish(data: dict, date: str) -> None:
    if step := current(data, date):
        data["days"].setdefault(date, []).append(step)


def calories(data: dict, date: str) -> int:
    return sum(data["meals"][step]["kcal"] for step in steps_done(data, date) if step in data["meals"])

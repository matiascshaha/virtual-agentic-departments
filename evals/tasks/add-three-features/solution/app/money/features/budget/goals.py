"""What is being saved for."""

from ... import amounts, dates


def lines(data: dict, month: str) -> list[str]:
    return [f"{name:<12}{_state(data, name, month)}" for name in sorted(data["goals"])] or ["No goals yet."]


def _state(data: dict, name: str, month: str) -> str:
    goal = data["goals"][name]
    saved = sum(put["cents"] for put in data["put"] if put["name"] == name and put["month"] <= month)
    missing, months = goal["cents"] - saved, dates.between(month, goal["by"])
    if missing <= 0:
        state = "reached"
    elif months <= 0:
        state = f"{amounts.show(missing)} missing"
    else:
        state = f"{amounts.show(-(-missing // months))} a month"
    return f"{amounts.show(saved):>12} of {amounts.show(goal['cents'])}, {state}"

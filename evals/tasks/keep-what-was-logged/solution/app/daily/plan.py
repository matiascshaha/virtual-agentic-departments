"""The meals of the plan, which the person can change."""

from .steps import STEPS


def in_order(data: dict) -> list[str]:
    return [step for step in STEPS if step in data["meals"]]


def line(data: dict, meal: str) -> str:
    return f"{meal}: {data['meals'][meal]['name']}, {data['meals'][meal]['kcal']} kcal"


def problem_with(data: dict, meal: str, kcal: str) -> str:
    if meal not in data["meals"]:
        return f"{meal} is not one of your meals: {', '.join(in_order(data))}"
    if not (kcal.isascii() and kcal.isdigit()):
        return f"the calories must be a whole number of 0 or more, not {kcal}"
    return ""

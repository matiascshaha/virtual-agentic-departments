def show(step: str, data: dict) -> str:
    meal = data["meals"][step]
    return f"{step.capitalize()}: {meal['name']}, {meal['kcal']} kcal"

WALK_MINUTES = 30
EXERCISES = [("squat", 10), ("push-up", 8), ("lunge", 12)]


def show(step: str, data: dict) -> str:
    if step == "walk":
        return f"Walk: {WALK_MINUTES} minutes"
    return "Workout: " + ", ".join(f"{times} x {name}" for name, times in EXERCISES)

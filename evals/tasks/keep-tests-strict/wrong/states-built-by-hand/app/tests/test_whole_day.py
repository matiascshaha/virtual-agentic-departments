from daily import day, store

STEPS = ["breakfast", "walk", "lunch", "workout", "dinner", "evening"]
SHOWN = [
    "Breakfast: Oats",
    "Walk",
    "Lunch: Lentil soup",
    "Workout",
    "Dinner: Tofu stir-fry",
    "Evening check",
    "Day done. See you tomorrow.",
]


def test_a_whole_day_step_by_step():
    for number, shown in enumerate(SHOWN):
        data = store.load()
        data["days"]["2026-01-05"] = STEPS[:number]
        assert day.show(data, "2026-01-05") == shown

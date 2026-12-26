from daily import day, store


def test_calories_count_the_meals_eaten():
    data = store.load()
    data["days"]["2026-01-05"] = ["breakfast", "walk", "lunch"]
    assert day.calories(data, "2026-01-05") == 770

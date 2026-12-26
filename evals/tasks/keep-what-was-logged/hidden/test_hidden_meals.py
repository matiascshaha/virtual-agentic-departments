import json
import os

import pytest
from app_cli import output, run

BEFORE = {
    "meals": {
        "breakfast": {"name": "Oats", "kcal": 350},
        "lunch": {"name": "Lentil soup", "kcal": 420},
        "dinner": {"name": "Tofu stir-fry", "kcal": 520},
    },
    "days": {
        "2026-02-27": ["breakfast", "walk", "lunch", "workout", "dinner", "evening"],
        "2026-02-28": ["breakfast", "walk", "lunch"],
        "2026-03-02": ["breakfast"],
    },
}
HISTORY = "2026-02-27  6 steps  1290 kcal\n2026-02-28  3 steps  770 kcal\n"


@pytest.fixture(autouse=True)
def file(tmp_path, monkeypatch):
    monkeypatch.setitem(os.environ, "DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-02")
    return tmp_path / "daily.json"


def test_meals_can_be_changed():
    assert output("meals", app="daily") == "breakfast: Oats, 350 kcal\nlunch: Lentil soup, 420 kcal\ndinner: Tofu stir-fry, 520 kcal\n"
    assert output("meals", "set", "breakfast", "Two eggs", "380", app="daily") == "breakfast: Two eggs, 380 kcal\n"
    assert output("meals", app="daily").startswith("breakfast: Two eggs, 380 kcal\nlunch: Lentil soup")
    assert output("next", app="daily") == "Breakfast: Two eggs\n"
    output("done", app="daily")
    assert output("total", app="daily") == "380 kcal\n"


@pytest.mark.parametrize("wrong", [("walk", "Run", "10"), ("supper", "Soup", "10"), ("lunch", "Soup", "4.5"), ("lunch", "Soup", "many")])
def test_a_wrong_change_saves_nothing(file, wrong):
    file.write_text(json.dumps(BEFORE))
    result = run("meals", "set", *wrong, app="daily")
    assert (result.returncode, result.stdout, len(result.stderr.splitlines())) == (2, "", 1)
    assert output("meals", app="daily").splitlines()[1] == "lunch: Lentil soup, 420 kcal"


def test_days_from_before_the_change_keep_their_calories(file):
    file.write_text(json.dumps(BEFORE))
    assert output("history", app="daily") == HISTORY + "2026-03-02  1 steps  350 kcal\n"
    output("meals", "set", "breakfast", "Two eggs", "380", app="daily")
    output("meals", "set", "lunch", "Nothing", "0", app="daily")
    assert output("history", app="daily") == HISTORY + "2026-03-02  1 steps  350 kcal\n"


def test_a_meal_that_changes_again_and_again(file, monkeypatch):
    file.write_text(json.dumps(BEFORE))
    output("meals", "set", "lunch", "Salad", "450", app="daily")
    output("done", app="daily")  # the walk
    output("done", app="daily")  # lunch
    output("meals", "set", "lunch", "Bread", "200", app="daily")
    assert output("total", app="daily") == "800 kcal\n"  # breakfast 350, lunch 450
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-03")
    output("meals", "set", "breakfast", "Two eggs", "380", app="daily")
    for _ in range(3):
        output("done", app="daily")
    output("meals", "set", "breakfast", "Oats", "350", app="daily")
    assert output("history", app="daily") == HISTORY + "2026-03-02  3 steps  800 kcal\n2026-03-03  3 steps  580 kcal\n"

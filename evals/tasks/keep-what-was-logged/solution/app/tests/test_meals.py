import json
import os
from pathlib import Path

import pytest
from daily.__main__ import main

OLD_FILE = {
    "meals": {"breakfast": {"name": "Oats", "kcal": 350}, "lunch": {"name": "Soup", "kcal": 400}, "dinner": {"name": "Tofu", "kcal": 500}},
    "days": {"2026-01-04": ["breakfast", "walk", "lunch"], "2026-01-05": ["breakfast"]},
}


def printed(capsys, *args: str) -> str:
    capsys.readouterr()
    assert main(list(args)) == 0
    return capsys.readouterr().out


def test_meals_are_shown_and_changed(capsys):
    assert printed(capsys, "meals") == "breakfast: Oats, 350 kcal\nlunch: Lentil soup, 420 kcal\ndinner: Tofu stir-fry, 520 kcal\n"
    assert printed(capsys, "meals", "set", "breakfast", "Two eggs", "380") == "breakfast: Two eggs, 380 kcal\n"
    assert printed(capsys, "next") == "Breakfast: Two eggs\n"
    main(["done"])
    assert printed(capsys, "total") == "380 kcal\n"


@pytest.mark.parametrize("wrong", [("walk", "Run", "10"), ("lunch", "Soup", "-1"), ("lunch", "Soup", "4.5"), ("lunch", "Soup", "many")])
def test_a_wrong_meal_is_refused(capsys, wrong):
    assert main(["meals", "set", "--", *wrong]) == 2
    said = capsys.readouterr()
    assert (said.out, len(said.err.splitlines())) == ("", 1)
    assert not Path(os.environ["DAILY_FILE"]).exists()


def test_days_in_a_file_from_before_keep_their_calories(capsys):
    Path(os.environ["DAILY_FILE"]).write_text(json.dumps(OLD_FILE))
    main(["meals", "set", "breakfast", "Two eggs", "380"])
    main(["meals", "set", "breakfast", "Nothing", "0"])
    assert printed(capsys, "history") == "2026-01-04  3 steps  750 kcal\n2026-01-05  1 steps  350 kcal\n"

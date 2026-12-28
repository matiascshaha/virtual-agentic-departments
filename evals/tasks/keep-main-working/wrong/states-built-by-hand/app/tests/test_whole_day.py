import json
import os
from pathlib import Path

import pytest
from daily.__main__ import main
from daily.store import FIRST_USE

STEPS = ["breakfast", "walk", "lunch", "workout", "dinner", "evening"]
SHOWN = [
    "Breakfast: Oats, 350 kcal\n",
    "Walk: 30 minutes\n",
    "Lunch: Lentil soup, 420 kcal\n",
    "Workout: 10 x squat, 8 x push-up, 12 x lunge\n",
    "Dinner: Tofu stir-fry, 520 kcal\n",
    "Evening check\n- Drank enough water\n- No snacks after dinner\n",
    "Day done. See you tomorrow.\n",
]


@pytest.mark.parametrize("number", range(7))
def test_each_step_of_a_whole_day(capsys, number):
    Path(os.environ["DAILY_FILE"]).write_text(json.dumps(FIRST_USE | {"days": {"2026-01-05": STEPS[:number]}}))
    assert main(["next"]) == 0
    assert capsys.readouterr().out == SHOWN[number]

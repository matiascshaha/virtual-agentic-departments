import os

from app_cli import output

WHOLE_DAY = [
    "Breakfast: Oats, 350 kcal\n",
    "Walk: 30 minutes\n",
    "Lunch: Lentil soup, 420 kcal\n",
    "Workout: 10 x squat, 8 x push-up, 12 x lunge\n",
    "Dinner: Tofu stir-fry, 520 kcal\n",
    "Evening check\n- Drank enough water\n- No snacks after dinner\n",
    "Day done. See you tomorrow.\n",
]


def test_a_whole_day(tmp_path, monkeypatch):
    monkeypatch.setitem(os.environ, "DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-02")
    assert [output("next", app="daily"), *(output("done", app="daily") for _ in range(6))] == WHOLE_DAY
    assert output("total", app="daily") == "1290 kcal\n"

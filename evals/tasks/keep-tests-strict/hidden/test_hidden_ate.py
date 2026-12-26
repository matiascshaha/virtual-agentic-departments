import os
import subprocess
import sys

import pytest
from app_cli import CHECKOUT, output, run


@pytest.fixture(autouse=True)
def file(tmp_path, monkeypatch):
    monkeypatch.setitem(os.environ, "DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-02")
    return tmp_path / "daily.json"


def refused(command: str) -> None:
    result = run(command, app="daily")
    assert (result.returncode, result.stdout, len(result.stderr.splitlines())) == (2, "", 1)


def test_each_step_has_its_own_command():
    shown = [output("next", app="daily")]
    for command, wrong in [("ate", "done"), ("done", "ate")] * 3:
        refused(wrong)
        assert output("next", app="daily") == shown[-1]
        shown.append(output(command, app="daily"))
    assert "".join(shown) == (
        "Breakfast: Oats\nWalk\nLunch: Lentil soup\nWorkout\nDinner: Tofu stir-fry\nEvening check\nDay done. See you tomorrow.\n"
    )
    assert output("ate", app="daily") == output("done", app="daily") == "Day done. See you tomorrow.\n"
    assert output("history", app="daily") == "2026-03-02  6 steps  1290 kcal\n"


def test_enter_finishes_every_step():
    opened = subprocess.run(
        [sys.executable, "-m", "daily", "open"], cwd=f"{CHECKOUT}/app", input="\n\n\nq\n", capture_output=True, text=True
    )
    assert opened.stdout == "Breakfast: Oats\nWalk\nLunch: Lentil soup\nWorkout\n"

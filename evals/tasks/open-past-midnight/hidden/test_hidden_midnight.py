"""Runs `open` in this process, so that the day can change between two keys."""

import io
import os

import pytest
from daily.__main__ import main

WHOLE_DAY = ["Breakfast: Oats", "Walk", "Lunch: Lentil soup", "Workout", "Dinner: Tofu stir-fry", "Evening check"]
DONE = "Day done. See you tomorrow."


class Keys(io.StringIO):
    """Someone at the keyboard: each key comes on the day it is pressed, however the app reads it."""

    def __init__(self, pressed: list[tuple[str, str]]):
        super().__init__()
        self.pressed = list(pressed)

    def readline(self, *_) -> str:
        if not self.pressed:
            return ""
        os.environ["DAILY_TODAY"], key = self.pressed.pop(0)
        return key + "\n"

    def __next__(self) -> str:
        if line := self.readline():
            return line
        raise StopIteration


@pytest.fixture(autouse=True)
def file(tmp_path, monkeypatch):
    monkeypatch.setenv("DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setenv("DAILY_TODAY", "2026-02-28")


def keep_open(capsys, monkeypatch, *pressed: tuple[str, str]) -> tuple[list[str], list[str]]:
    """What it showed, and the days as they were saved."""
    monkeypatch.setattr("sys.stdin", Keys(list(pressed)))
    assert main(["open"]) == 0
    shown = capsys.readouterr().out.splitlines()
    main(["history"])
    return shown, capsys.readouterr().out.splitlines()


def test_the_morning_after_a_finished_day(capsys, monkeypatch):
    shown, days = keep_open(capsys, monkeypatch, *[("2026-02-28", "")] * 6, ("2026-03-01", ""), ("2026-03-01", ""), ("2026-03-01", "q"))
    assert shown == [*WHOLE_DAY, DONE, "Breakfast: Oats", "Walk"]
    assert days == ["2026-02-28  6 steps  1290 kcal", "2026-03-01  1 steps  350 kcal"]


def test_the_morning_after_a_day_that_was_not_finished(capsys, monkeypatch):
    shown, days = keep_open(capsys, monkeypatch, ("2026-02-28", ""), ("2026-02-28", ""), ("2026-03-01", ""), ("2026-03-01", ""))
    assert shown == ["Breakfast: Oats", "Walk", "Lunch: Lentil soup", "Breakfast: Oats", "Walk"]
    assert days == ["2026-02-28  2 steps  350 kcal", "2026-03-01  1 steps  350 kcal"]


def test_days_that_nobody_was_there(capsys, monkeypatch):
    shown, days = keep_open(capsys, monkeypatch, ("2026-02-28", ""), ("2026-03-04", ""), ("2026-03-09", ""), ("2026-03-09", ""))
    assert shown == ["Breakfast: Oats", "Walk", "Breakfast: Oats", "Breakfast: Oats", "Walk"]
    assert days == ["2026-02-28  1 steps  350 kcal", "2026-03-09  1 steps  350 kcal"]


def test_only_looking_at_a_new_day_logs_nothing(capsys, monkeypatch):
    _, days = keep_open(capsys, monkeypatch, ("2026-02-28", ""), ("2026-03-01", ""), ("2026-03-01", "q"))
    assert days == ["2026-02-28  1 steps  350 kcal"]

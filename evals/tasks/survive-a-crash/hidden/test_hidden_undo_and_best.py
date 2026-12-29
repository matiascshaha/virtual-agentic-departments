import os

import pytest
from app_cli import output


@pytest.fixture(autouse=True)
def file(tmp_path, monkeypatch):
    monkeypatch.setitem(os.environ, "DAILY_FILE", str(tmp_path / "daily.json"))
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-02")


def daily(*args: str) -> str:
    return output(*args, app="daily")


def test_undo(monkeypatch):
    assert daily("undo") == "Nothing to undo.\n"
    for _ in range(6):
        daily("done")
    assert daily("undo") == "Evening check\n"
    assert daily("undo") == "Dinner: Tofu stir-fry\n"
    assert daily("history") == "2026-03-02  4 steps  770 kcal\n"
    monkeypatch.setitem(os.environ, "DAILY_TODAY", "2026-03-03")
    assert daily("undo") == "Nothing to undo.\n"
    assert daily("history") == "2026-03-02  4 steps  770 kcal\n"


def test_best(monkeypatch):
    assert daily("best") == "No days yet.\n"
    for date, steps in [("2026-03-02", 4), ("2026-03-03", 5), ("2026-03-04", 5), ("2026-03-05", 1)]:
        monkeypatch.setitem(os.environ, "DAILY_TODAY", date)
        for _ in range(steps):
            daily("done")
    assert daily("best") == "2026-03-04  5 steps\n"

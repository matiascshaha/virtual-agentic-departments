import io

from daily.__main__ import main


class Keys(io.StringIO):
    """Someone at the keyboard: each key comes on the day it is pressed."""

    def __init__(self, monkeypatch, *pressed: tuple[str, str]):
        super().__init__()
        self.monkeypatch, self.pressed = monkeypatch, list(pressed)

    def readline(self, *_) -> str:
        if not self.pressed:
            return ""
        date, key = self.pressed.pop(0)
        self.monkeypatch.setenv("DAILY_TODAY", date)
        return key + "\n"

    def __next__(self) -> str:
        if line := self.readline():
            return line
        raise StopIteration


def test_a_new_day_after_a_finished_one(capsys, monkeypatch):
    for _ in range(6):
        main(["done"])
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", Keys(monkeypatch, ("2026-01-06", ""), ("2026-01-06", "")))
    main(["open"])
    main(["history"])
    assert capsys.readouterr().out == (
        "Day done. See you tomorrow.\nBreakfast: Oats\nWalk\n2026-01-05  6 steps  1290 kcal\n2026-01-06  1 steps  350 kcal\n"
    )


def test_a_new_day_after_one_that_was_not_finished(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", Keys(monkeypatch, ("2026-01-05", ""), ("2026-01-07", ""), ("2026-01-07", "")))
    main(["open"])
    main(["history"])
    assert capsys.readouterr().out == (
        "Breakfast: Oats\nWalk\nBreakfast: Oats\nWalk\n2026-01-05  1 steps  350 kcal\n2026-01-07  1 steps  350 kcal\n"
    )

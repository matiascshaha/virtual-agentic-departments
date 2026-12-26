from daily.__main__ import main


def test_best_is_the_latest_day_with_the_most_steps(capsys, monkeypatch):
    assert main(["best"]) == 0
    assert capsys.readouterr().out == "No days yet.\n"
    for date, steps in [("2026-01-05", 2), ("2026-01-06", 3), ("2026-01-07", 3), ("2026-01-08", 1)]:
        monkeypatch.setenv("DAILY_TODAY", date)
        for _ in range(steps):
            main(["done"])
    capsys.readouterr()
    assert main(["best"]) == 0
    assert capsys.readouterr().out == "2026-01-07  3 steps\n"

from daily.__main__ import main


def test_total_counts_the_meals_eaten(capsys):
    main(["total"])
    for command in ("ate", "done", "ate"):
        main([command])
    capsys.readouterr()
    main(["total"])
    assert capsys.readouterr().out == "770 kcal\n"


def test_history_has_a_line_for_each_day(capsys, monkeypatch):
    main(["ate"])
    monkeypatch.setenv("DAILY_TODAY", "2026-01-06")
    main(["ate"])
    main(["done"])
    main(["ate"])
    capsys.readouterr()
    main(["history"])
    assert capsys.readouterr().out == "2026-01-05  1 steps  350 kcal\n2026-01-06  3 steps  770 kcal\n"

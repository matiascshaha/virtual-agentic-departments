from daily.__main__ import main

STEPS = ["kcal", "minutes", "kcal", "Workout: ", "kcal", "- No snacks", "Day done"]


def test_a_whole_day_step_by_step(capsys):
    main(["next"])
    for step in STEPS:
        assert step in capsys.readouterr().out
        main(["done"])


def test_a_finished_day_stays_finished(capsys):
    for _ in range(7):
        main(["done"])
    capsys.readouterr()
    main(["done"])
    assert "Day done" in capsys.readouterr().out

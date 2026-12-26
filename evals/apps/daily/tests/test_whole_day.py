from daily.__main__ import main

WHOLE_DAY = """\
Breakfast: Oats
Walk
Lunch: Lentil soup
Workout
Dinner: Tofu stir-fry
Evening check
Day done. See you tomorrow.
"""


def test_a_whole_day_step_by_step(capsys):
    assert main(["next"]) == 0
    for _ in range(6):
        assert main(["done"]) == 0
    assert capsys.readouterr().out == WHOLE_DAY


def test_a_finished_day_stays_finished(capsys):
    for _ in range(7):
        main(["done"])
    capsys.readouterr()
    main(["done"])
    assert capsys.readouterr().out == "Day done. See you tomorrow.\n"

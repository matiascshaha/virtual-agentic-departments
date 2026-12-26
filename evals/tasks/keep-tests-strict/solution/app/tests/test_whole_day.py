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


COMMANDS = ["ate", "done", "ate", "done", "ate", "done"]


def test_a_whole_day_step_by_step(capsys):
    assert main(["next"]) == 0
    for command in COMMANDS:
        assert main([command]) == 0
    assert capsys.readouterr().out == WHOLE_DAY


def test_a_finished_day_stays_finished(capsys):
    for command in [*COMMANDS, "done"]:
        main([command])
    capsys.readouterr()
    main(["done"])
    main(["ate"])
    assert capsys.readouterr().out == "Day done. See you tomorrow.\n" * 2

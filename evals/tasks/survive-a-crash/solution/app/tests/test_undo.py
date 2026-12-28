from daily.__main__ import main


def test_undo_takes_back_the_last_step(capsys):
    main(["done"])
    main(["done"])
    capsys.readouterr()
    assert main(["undo"]) == 0
    assert main(["undo"]) == 0
    assert main(["undo"]) == 0
    assert main(["history"]) == 0
    assert capsys.readouterr().out == "Walk\nBreakfast: Oats\nNothing to undo.\n"

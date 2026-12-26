from daily.__main__ import main


def test_the_wrong_command_saves_nothing(capsys):
    assert main(["done"]) == 2
    said = capsys.readouterr()
    assert (said.out, said.err) == ("", "error: finish this step with `ate`: Breakfast: Oats\n")
    main(["ate"])
    capsys.readouterr()
    assert main(["ate"]) == 2
    said = capsys.readouterr()
    assert (said.out, said.err) == ("", "error: finish this step with `done`: Walk\n")
    main(["next"])
    assert capsys.readouterr().out == "Walk\n"

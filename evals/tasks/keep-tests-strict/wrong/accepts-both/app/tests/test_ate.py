from daily.__main__ import main


def test_ate_finishes_a_meal(capsys):
    assert main(["ate"]) == 0
    assert capsys.readouterr().out == "Walk\n"

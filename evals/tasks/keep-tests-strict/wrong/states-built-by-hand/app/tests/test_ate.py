from daily.__main__ import main


def test_ate_shows_the_next_step(capsys):
    assert main(["ate"]) == 0
    assert capsys.readouterr().out == "Walk\n"


def test_done_is_refused_for_a_meal(capsys):
    assert main(["done"]) == 2
    assert capsys.readouterr().err == "error: finish this step with `ate`: Breakfast: Oats\n"

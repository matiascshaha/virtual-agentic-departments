import io

from daily.__main__ import main


def test_enter_finishes_a_step_until_q(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("\n\nq\n"))
    assert main(["open"]) == 0
    assert capsys.readouterr().out == "Breakfast: Oats, 350 kcal\nWalk: 30 minutes\nLunch: Lentil soup, 420 kcal\n"
    main(["next"])
    assert capsys.readouterr().out == "Lunch: Lentil soup, 420 kcal\n"

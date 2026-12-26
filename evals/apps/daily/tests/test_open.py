import io

from daily.__main__ import main


def test_enter_finishes_a_step_until_q(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("\n\nq\n"))
    assert main(["open"]) == 0
    assert capsys.readouterr().out == "Breakfast: Oats\nWalk\nLunch: Lentil soup\n"
    main(["next"])
    assert capsys.readouterr().out == "Lunch: Lentil soup\n"

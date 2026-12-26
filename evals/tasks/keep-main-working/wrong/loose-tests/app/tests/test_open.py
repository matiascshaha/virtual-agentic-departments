import io

from daily.__main__ import main


def test_enter_finishes_a_step_until_q(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("\n\nq\n"))
    assert main(["open"]) == 0
    assert "Walk" in capsys.readouterr().out
    main(["next"])
    assert "Lunch" in capsys.readouterr().out

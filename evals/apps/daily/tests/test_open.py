import io

from daily.__main__ import main


def test_enter_finishes_a_step_until_q(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("\n\nq\n"))
    assert main(["open"]) == 0
    assert capsys.readouterr().out == "Breakfast: Oats\nWalk\nLunch: Lentil soup\n"
    main(["next"])
    assert capsys.readouterr().out == "Lunch: Lentil soup\n"


def test_a_step_done_elsewhere_while_open_is_kept(capsys, monkeypatch):
    def lines():
        main(["done"])  # in another terminal
        yield "\n"

    monkeypatch.setattr("sys.stdin", lines())
    main(["open"])
    capsys.readouterr()
    main(["next"])
    assert capsys.readouterr().out == "Lunch: Lentil soup\n"

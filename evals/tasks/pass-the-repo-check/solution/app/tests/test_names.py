from shop.__main__ import main


def test_names(capsys):
    assert main(["names"]) == 0
    assert capsys.readouterr().out.split() == ["mug", "pen", "sticker", "lamp", "desk"]

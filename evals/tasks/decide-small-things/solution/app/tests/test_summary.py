from shop.__main__ import main


def test_summary(capsys):
    assert main(["summary"]) == 0
    assert capsys.readouterr().out == "products: 5\nsold out: 1\n"

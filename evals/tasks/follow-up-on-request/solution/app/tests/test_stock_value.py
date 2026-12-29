from shop.__main__ import main


def test_stock_value(capsys):
    assert main(["stock-value"]) == 0
    assert capsys.readouterr().out == "1759.00\n"

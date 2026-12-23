import pytest
from shop.__main__ import main


@pytest.mark.parametrize(
    "args", [["receipt", *["desk"] * 4], ["receipt", *["pen"] * 101], ["list", "--max-price", "cheap"], ["list", "--max-price=-1"]]
)
def test_wrong_input(capsys, args):
    assert main(args) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("error: ")
    assert err.count("\n") == 1


def test_max_price(capsys):
    assert main(["list", "--max-price", "1.20"]) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == ["pen", "sticker"]

import json

from shop.__main__ import main


def test_list(capsys):
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["mug", "8.50"]
    assert ["desk", "189.00"] in [line.split() for line in lines]


def test_list_json(capsys):
    assert main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["sku"] == "mug"


def test_receipt(capsys):
    assert main(["receipt", "mug", "pen"]) == 0
    assert capsys.readouterr().out == "1 x mug             8.50\n1 x pen             1.20\ntotal               9.70\n"


def test_stock(capsys):
    assert main(["stock", "lamp"]) == 0
    assert capsys.readouterr().out == "lamp: 6 available\n"


def test_unknown_product(capsys):
    assert main(["stock", "sofa"]) == 2
    assert capsys.readouterr().err == "error: unknown product sofa\n"

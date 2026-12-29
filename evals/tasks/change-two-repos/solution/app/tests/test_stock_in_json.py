import json

from shop.__main__ import main


def test_stock_in_json(capsys):
    assert main(["list", "--json"]) == 0
    assert {p["sku"]: p["stock"] for p in json.loads(capsys.readouterr().out)}["sticker"] == 0

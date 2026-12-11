import json

from inventory.__main__ import main


def test_report_json(capsys):
    assert main(["report", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    assert items[0] == {"name": "bolt", "quantity": 120, "price": 0.25}
    assert [i["name"] for i in items] == ["bolt", "nut", "washer"]

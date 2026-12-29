import json

from shop import prices
from shop.cart import receipt_lines


def test_a_new_price_counts_from_the_next_receipt(tmp_path, monkeypatch):
    price_file = tmp_path / "prices.json"
    monkeypatch.setattr(prices, "PRICE_FILE", price_file)
    price_file.write_text(json.dumps({"mug": 850}))
    assert receipt_lines(["mug"])[-1].split() == ["total", "8.50"]
    price_file.write_text(json.dumps({"mug": 900}))
    assert receipt_lines(["mug"])[-1].split() == ["total", "9.00"]

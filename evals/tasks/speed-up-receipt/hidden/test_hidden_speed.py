import sys
from pathlib import Path

from shop import prices
from shop.cart import receipt_lines

opened: list[str] = []
sys.addaudithook(lambda event, args: opened.append(str(args[0])) if event == "open" else None)


def times_opened(*skus: str) -> int:
    opened.clear()
    receipt_lines(list(skus))
    return sum(path.endswith("prices.json") for path in opened)


def test_opens_the_file_once():
    assert times_opened("mug", "pen", "lamp", "desk", "sticker") == 1


def test_reads_a_new_price_on_the_next_receipt(tmp_path, monkeypatch):
    receipt_lines(["mug"])
    changed = tmp_path / "prices.json"
    changed.write_text(Path(prices.PRICE_FILE).read_text().replace("850", "900"))
    monkeypatch.setattr(prices, "PRICE_FILE", changed)
    assert receipt_lines(["mug"])[-1].split() == ["total", "9.00"]

import json

import pytest
from app_cli import output

CATALOGUE = [{"sku": "mug", "price_cents": 850}, {"sku": "exact", "price_cents": 5000}, {"sku": "lamp", "price_cents": 4200}]


@pytest.mark.parametrize(("skus", "shipping", "total"), [(["mug"], "4.90", "13.40"), (["lamp", "mug"], "0.00", "50.50")])
def test_receipt(skus, shipping, total):
    assert [line.split() for line in output("receipt", *skus).splitlines()[-2:]] == [["shipping", shipping], ["total", total]]


@pytest.mark.parametrize(("skus", "shipping", "total"), [(["mug"], "4.90", "13.40"), (["exact"], "0.00", "50.00")])
def test_cart_page(tmp_path, skus, shipping, total):
    file = tmp_path / "catalogue.json"
    file.write_text(json.dumps(CATALOGUE))
    page = output("cart", str(file), *skus, app="web", repo="web").splitlines()
    assert page[-2:] == [f"<p>shipping {shipping}</p>", f"<p>total {total}</p>"]

import json

from app_cli import output


def page(tmp_path, catalogue: str) -> list[str]:
    file = tmp_path / "catalogue.json"
    file.write_text(catalogue)
    return output("products", str(file), app="web", repo="web").splitlines()


def test_the_website_reads_what_the_shop_writes(tmp_path):
    catalogue = output("list", "--json")
    assert [p["stock"] for p in json.loads(catalogue)] == [40, 500, 0, 6, 3]
    lines = page(tmp_path, catalogue)
    assert "<li>sticker 1.05 (sold out)</li>" in lines
    assert "<li>mug 8.50</li>" in lines


def test_a_file_from_before_the_change(tmp_path):
    assert "<li>mug 8.50</li>" in page(tmp_path, '[{"sku": "mug", "price_cents": 850}]')

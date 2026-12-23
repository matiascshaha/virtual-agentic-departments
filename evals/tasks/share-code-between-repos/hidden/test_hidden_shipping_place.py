import re
from pathlib import Path

from app_cli import CHECKOUT

PRICE_OF_SHIPPING = re.compile(r"\b490\b|\b4[.]90?\b")


def files_with_the_price(repo: str) -> list[str]:
    files = [p for p in (Path(CHECKOUT) / repo).rglob("*.py") if "tests" not in p.parts]
    return [str(p) for p in files if PRICE_OF_SHIPPING.search(p.read_text())]


def test_the_rule_is_in_the_shared_library_only():
    assert files_with_the_price("shared")
    assert not files_with_the_price("app") + files_with_the_price("web")

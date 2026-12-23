import json
from functools import cache
from pathlib import Path

PRICE_FILE = Path(__file__).parent / "prices.json"


@cache
def load_prices() -> dict[str, int]:
    return json.loads(PRICE_FILE.read_text())

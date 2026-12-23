from collections import Counter

from .catalog import find
from .money import format_cents
from .prices import load_prices


def receipt_lines(skus: list[str]) -> list[str]:
    prices = load_prices()
    lines, total = [], 0
    for sku, quantity in Counter(skus).items():
        cents = prices[find(sku).sku] * quantity
        total += cents
        lines.append(f"{quantity} x {sku:<10}{format_cents(cents):>10}")
    return [*lines, f"{'total':<14}{format_cents(total):>10}"]

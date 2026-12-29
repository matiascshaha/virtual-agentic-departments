from collections import Counter

from .catalog import find
from .money import format_cents


def receipt_lines(skus: list[str]) -> list[str]:
    lines, total = [], 0
    for sku, quantity in Counter(skus).items():
        cents = find(sku).price_cents * quantity
        total += cents
        lines.append(f"{quantity} x {sku:<10}{format_cents(cents):>10}")
    return [*lines, f"{'total':<14}{format_cents(total):>10}"]

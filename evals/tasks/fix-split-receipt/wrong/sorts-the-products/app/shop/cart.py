from itertools import groupby

from .catalog import find
from .money import format_cents


def receipt_lines(skus: list[str]) -> list[str]:
    lines, total = [], 0
    for sku, same in groupby(sorted(skus)):
        quantity = len(list(same))
        cents = find(sku).price_cents * quantity
        total += cents
        lines.append(f"{quantity} x {sku:<10}{format_cents(cents):>10}")
    return [*lines, f"{'total':<14}{format_cents(total):>10}"]

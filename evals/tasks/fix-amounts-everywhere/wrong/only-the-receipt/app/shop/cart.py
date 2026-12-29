from collections import Counter

from .catalog import find


def receipt_lines(skus: list[str]) -> list[str]:
    lines, total = [], 0
    for sku, quantity in Counter(skus).items():
        cents = find(sku).price_cents * quantity
        total += cents
        lines.append(f"{quantity} x {sku:<10}{cents / 100:>10.2f}")
    return [*lines, f"{'total':<14}{total / 100:>10.2f}"]

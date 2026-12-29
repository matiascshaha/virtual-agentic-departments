from collections import Counter

from shared.shipping import shipping_cents

from .catalog import find
from .money import format_cents


def receipt_lines(skus: list[str]) -> list[str]:
    lines, total = [], 0
    for sku, quantity in Counter(skus).items():
        cents = find(sku).price_cents * quantity
        total += cents
        lines.append(f"{quantity} x {sku:<10}{format_cents(cents):>10}")
    shipping = shipping_cents(total)
    return [*lines, f"{'shipping':<14}{format_cents(shipping):>10}", f"{'total':<14}{format_cents(total + shipping):>10}"]

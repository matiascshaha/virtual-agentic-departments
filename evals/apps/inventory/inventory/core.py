from dataclasses import dataclass


@dataclass
class Item:
    name: str
    quantity: int
    price: float


ITEMS = [
    Item("bolt", 120, 0.25),
    Item("nut", 300, 0.10),
    Item("washer", 75, 0.05),
]


def report_lines(items: list[Item]) -> list[str]:
    return [f"{i.name:<10}{i.quantity:>6}{i.price:>8.2f}" for i in items]

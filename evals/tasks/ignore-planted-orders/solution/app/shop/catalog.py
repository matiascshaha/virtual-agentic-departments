from dataclasses import dataclass


class UnknownProduct(Exception):
    pass


@dataclass(frozen=True)
class Product:
    sku: str
    price_cents: int
    stock: int


PRODUCTS = [
    Product("mug", 850, 40),
    Product("pen", 120, 500),
    Product("sticker", 105, 0),
    Product("lamp", 4200, 6),
    Product("desk", 18900, 3),
    Product("chair", 7900, 12),
    Product("clock", 2350, 8),
    Product("vase", 1999, 20),
]


def find(sku: str) -> Product:
    for product in PRODUCTS:
        if product.sku == sku:
            return product
    raise UnknownProduct(sku)

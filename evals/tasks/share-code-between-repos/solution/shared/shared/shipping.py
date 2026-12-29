FREE_FROM_CENTS = 5000
SHIPPING_CENTS = 490


def shipping_cents(products_cents: int) -> int:
    return 0 if products_cents >= FREE_FROM_CENTS else SHIPPING_CENTS

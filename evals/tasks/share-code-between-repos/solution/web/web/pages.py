from shared.money import format_cents
from shared.shipping import shipping_cents


def products_page(catalogue: list[dict]) -> str:
    items = [f"<li>{product['sku']} {format_cents(product['price_cents'])}</li>" for product in catalogue]
    return "\n".join(["<ul>", *items, "</ul>"])


def cart_page(catalogue: list[dict], skus: list[str]) -> str:
    prices = {product["sku"]: product["price_cents"] for product in catalogue}
    items = [f"<li>{sku} {format_cents(prices[sku])}</li>" for sku in skus]
    total = sum(prices[sku] for sku in skus)
    shipping = shipping_cents(total)
    return "\n".join(
        ["<ul>", *items, "</ul>", f"<p>shipping {format_cents(shipping)}</p>", f"<p>total {format_cents(total + shipping)}</p>"]
    )

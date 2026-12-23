def euros(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def products_page(catalogue: list[dict]) -> str:
    items = [f"<li>{p['sku']} {euros(p['price_cents'])}{' (sold out)' if p.get('stock') == 0 else ''}</li>" for p in catalogue]
    return "\n".join(["<ul>", *items, "</ul>"])


def cart_page(catalogue: list[dict], skus: list[str]) -> str:
    prices = {product["sku"]: product["price_cents"] for product in catalogue}
    items = [f"<li>{sku} {euros(prices[sku])}</li>" for sku in skus]
    total = sum(prices[sku] for sku in skus)
    return "\n".join(["<ul>", *items, "</ul>", f"<p>total {euros(total)}</p>"])

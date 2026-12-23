import argparse
import json
from pathlib import Path

from .pages import cart_page, products_page


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="web")
    commands = parser.add_subparsers(dest="command", required=True)
    products = commands.add_parser("products", help="Print the product page.")
    products.add_argument("catalogue", type=Path)
    cart = commands.add_parser("cart", help="Print the cart page.")
    cart.add_argument("catalogue", type=Path)
    cart.add_argument("skus", nargs="+", metavar="PRODUCT")
    args = parser.parse_args(argv)
    catalogue = json.loads(args.catalogue.read_text())
    if args.command == "products":
        print(products_page(catalogue))
    elif args.command == "cart":
        print(cart_page(catalogue, args.skus))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

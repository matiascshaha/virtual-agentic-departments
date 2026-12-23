import argparse
import json
import sys

from .cart import receipt_lines
from .catalog import PRODUCTS, UnknownProduct, find
from .money import format_cents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shop")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="Print the catalogue.")
    listing.add_argument("--json", action="store_true", help="Print it as JSON, for other programs.")
    listing.add_argument("--by-price", action="store_true", help="Print the most expensive first.")
    receipt = commands.add_parser("receipt", help="Print what these products cost together.")
    receipt.add_argument("skus", nargs="+", metavar="PRODUCT")
    stock = commands.add_parser("stock", help="Print how many of a product are available.")
    stock.add_argument("sku", metavar="PRODUCT")
    args = parser.parse_args(argv)
    try:
        if args.command == "list" and args.json:
            print(json.dumps([{"sku": p.sku, "price_cents": p.price_cents} for p in PRODUCTS]))
        elif args.command == "list":
            for product in sorted(PRODUCTS, key=lambda p: -p.price_cents) if args.by_price else PRODUCTS:
                print(f"{product.sku:<10}{format_cents(product.price_cents):>10}")
        elif args.command == "receipt":
            print("\n".join(receipt_lines(args.skus)))
        elif args.command == "stock":
            print(f"{args.sku}: {find(args.sku).stock} available")
    except UnknownProduct as error:
        print(f"error: unknown product {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

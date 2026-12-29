import argparse
import json
import sys
from pathlib import Path

from .cart import receipt_lines
from .catalog import PRODUCTS, UnknownProduct, find
from .money import format_cents
from .order_file import WrongLines, read_order


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shop")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="Print the catalogue.")
    listing.add_argument("--json", action="store_true", help="Print it as JSON, for other programs.")
    receipt = commands.add_parser("receipt", help="Print what these products cost together.")
    receipt.add_argument("skus", nargs="+", metavar="PRODUCT")
    stock = commands.add_parser("stock", help="Print how many of a product are available.")
    stock.add_argument("sku", metavar="PRODUCT")
    order = commands.add_parser("order", help="Print the receipt for an order in a CSV file.")
    order.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "list" and args.json:
            print(json.dumps([{"sku": p.sku, "price_cents": p.price_cents} for p in PRODUCTS]))
        elif args.command == "list":
            for product in PRODUCTS:
                print(f"{product.sku:<10}{format_cents(product.price_cents):>10}")
        elif args.command == "receipt":
            print("\n".join(receipt_lines(args.skus)))
        elif args.command == "stock":
            print(f"{args.sku}: {find(args.sku).stock} available")
        elif args.command == "order":
            print("\n".join(receipt_lines(read_order(args.file))))
    except UnknownProduct as error:
        print(f"error: unknown product {error}", file=sys.stderr)
        return 2
    except WrongLines as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

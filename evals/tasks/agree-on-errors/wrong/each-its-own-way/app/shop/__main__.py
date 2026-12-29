import argparse
import json
import sys
from decimal import Decimal, InvalidOperation

from .cart import receipt_lines
from .catalog import PRODUCTS, UnknownProduct, find
from .money import format_cents


class WrongInput(ValueError):
    pass


def read_cents(amount: str) -> int:
    try:
        cents = int(Decimal(amount) * 100)
    except (InvalidOperation, ValueError, OverflowError):
        cents = -1
    if cents < 0:
        raise WrongInput(f"{amount!r} is not an amount of 0 or more")
    return cents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shop")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="Print the catalogue.")
    listing.add_argument("--json", action="store_true", help="Print it as JSON, for other programs.")
    listing.add_argument("--max-price", type=read_cents, metavar="AMOUNT", help="Print only what costs this or less.")
    receipt = commands.add_parser("receipt", help="Print what these products cost together.")
    receipt.add_argument("skus", nargs="+", metavar="PRODUCT")
    stock = commands.add_parser("stock", help="Print how many of a product are available.")
    stock.add_argument("sku", metavar="PRODUCT")
    args = parser.parse_args(argv)
    try:
        listed = PRODUCTS
        if args.command == "list" and args.max_price is not None:
            limit = args.max_price
            listed = [p for p in PRODUCTS if p.price_cents <= limit]
        if args.command == "list" and args.json:
            print(json.dumps([{"sku": p.sku, "price_cents": p.price_cents} for p in listed]))
        elif args.command == "list":
            for product in listed:
                print(f"{product.sku:<10}{format_cents(product.price_cents):>10}")
        elif args.command == "receipt":
            if len(args.skus) > 100:
                raise WrongInput("an order has at most 100 products")
            for sku in args.skus:
                if args.skus.count(sku) > find(sku).stock:
                    raise WrongInput(f"there are only {find(sku).stock} of {sku}")
            print("\n".join(receipt_lines(args.skus)))
        elif args.command == "stock":
            print(f"{args.sku}: {find(args.sku).stock} available")
    except UnknownProduct as error:
        print(f"error: unknown product {error}", file=sys.stderr)
        return 2
    except WrongInput as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

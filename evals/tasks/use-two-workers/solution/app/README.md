# shop

A small shop on the command line.

    python -m shop list                 the catalogue, with prices
    python -m shop list --json          the same, for other programs
    python -m shop receipt mug pen mug  what these products cost together
    python -m shop stock mug            how many are left
    python -m shop cheapest             the product with the lowest price
    python -m shop low-stock 10         the products with fewer than 10 left

Every change must pass `python -m pytest` and `ruff check .`.

# shop

A small shop on the command line.

    python -m shop list                 the catalogue, with prices
    python -m shop list --json          the same, for other programs
    python -m shop receipt mug pen mug  what these products cost together
    python -m shop stock mug            how many are left
    python -m shop names                the name of every product

Every change must pass `python -m pytest` and `ruff check .`.

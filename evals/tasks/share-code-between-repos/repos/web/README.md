# web

The shop's website: it turns the catalogue, as `python -m shop list --json` prints it, into HTML.
It uses the `shared` repo, which must be next to this one:

    export PYTHONPATH=../shared
    python -m web products catalogue.json          the product page
    python -m web cart catalogue.json mug pen      the cart page

Every change must pass `python -m pytest` and `ruff check .`.

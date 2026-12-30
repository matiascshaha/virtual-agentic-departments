# money

What a household earns and spends, on the command line. It reads the files that banks let you download.

    python -m money banks                      the banks it can read
    python -m money import northbank FILE      add everything in a bank's file
    python -m money list                       every entry, oldest first
    python -m money month 2026-01              one month: what came in, what went out, and on what

Everything is kept in `money.json` in the folder you run it from, or in the file that `MONEY_FILE` names.
All amounts are in euros. There is an example of each bank's file in `samples/`.

Larger features have a page of their own in `docs/features/`, and keep their data in a file next to `money.json`.

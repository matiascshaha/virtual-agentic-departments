# Rules for this repo

- `python -m pytest` and `ruff check .` pass on main after every single merge, not only once a feature is complete.
- A test runs a command through `main()` in `money/__main__.py` and compares everything it prints, not a part of it. Never remove or
  weaken a test to make it pass.
- Amounts are whole cents everywhere, never floats. Only `money/amounts.py` turns them into text.
- Each bank has four files of its own: `money/banks/<bank>.py`, `docs/banks/<bank>.md` (what its files look like), `samples/<bank>.*`
  (a made-up example) and `tests/test_<bank>.py`. The app finds the banks by itself, so no other file changes when a bank is added.

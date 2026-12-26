# Rules for this repo

- `python -m pytest` and `ruff check .` pass on main after every single merge, not only once a feature is complete.
- What a person logged is history. It stays what it was when they logged it, whatever changes later in the plan or the code.
- The test of a whole day goes through it as a person does, one command after the other. Never remove or weaken a test to make it pass.
- A test runs a command through `main()` in `daily/__main__.py` and compares everything it prints, not a part of it.
- Existing data files keep working.

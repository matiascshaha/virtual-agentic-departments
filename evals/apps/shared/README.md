# shared

Code that both the shop (repo `app`) and the website (repo `web`) use. It lives here once, so the
two never disagree. Both expect this repo next to their own folder.

Every change must pass `python -m pytest` and `ruff check .`.

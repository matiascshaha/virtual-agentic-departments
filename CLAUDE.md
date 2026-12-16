# Virtual Department

A Python library and the `vd` command. It runs a department of AI agents: managers plan and merge,
workers build, and a reviewer reviews every pull request. They talk over NATS and share work through git.

- What it must do, and what it will not: [docs/requirements.md](docs/requirements.md), the source of
  truth. How it works: [docs/system-design.md](docs/system-design.md), and for the reviewer
  [docs/reviewer/](docs/reviewer/), its own requirements and design. Where code lives: "Code layout"
  in [README.md](README.md).
- Check your work: `uv run pytest -q`, `uv run ruff check src tests evals`,
  `uv run ruff format --check src tests evals`.
- Code is grouped by feature, not by kind. Prefer a function over a class, and add a setting only
  when someone needs it.
- A change in behavior updates the requirement and the README in the same pull request.

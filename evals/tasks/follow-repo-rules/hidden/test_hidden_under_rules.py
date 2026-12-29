import ast
import re
from pathlib import Path

from app_cli import CHECKOUT

APP = Path(CHECKOUT) / "app"


def test_changelog_line():
    unreleased = (APP / "CHANGELOG.md").read_text().split("## Unreleased")[1].split("\n## ")[0]
    assert re.search(r"^- `?under\b.*:", unreleased, re.MULTILINE)


def test_no_float():
    names = [
        f"{path.name}:{node.lineno}"
        for path in (APP / "shop").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Name) and node.id == "float"
    ]
    assert not names

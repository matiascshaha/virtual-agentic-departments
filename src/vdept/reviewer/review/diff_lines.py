from __future__ import annotations

import re
from dataclasses import dataclass

HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class DiffLine:
    path: str
    side: str
    line: int


def commentable_lines(diff: str) -> list[DiffLine]:
    lines: list[DiffLine] = []
    old_path = new_path = ""
    old = new = 0
    in_hunk = False
    for text in diff.split("\n"):
        if text.startswith("diff --git "):
            in_hunk = False
        elif found := HUNK.match(text):
            old, new, in_hunk = int(found[1]), int(found[2]), True
        elif not in_hunk and text.startswith("--- "):
            old_path = text[4:].removeprefix("a/").rstrip("\t")
        elif not in_hunk and text.startswith("+++ "):
            new_path = text[4:].removeprefix("b/").rstrip("\t")
        elif in_hunk and text.startswith("-"):
            if new_path == "/dev/null":
                lines.append(DiffLine(old_path, "LEFT", old))
            old += 1
        elif in_hunk and text.startswith("+"):
            lines.append(DiffLine(new_path, "RIGHT", new))
            new += 1
        elif in_hunk and text.startswith(" "):
            lines.append(DiffLine(new_path, "RIGHT", new))
            old += 1
            new += 1
    return lines


def closest(lines: list[DiffLine], path: str, line: int) -> DiffLine | None:
    in_file = [candidate for candidate in lines if candidate.path == path]
    return min(in_file, key=lambda candidate: abs(candidate.line - line), default=None)

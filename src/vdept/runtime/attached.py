"""The files that people attached to their messages (R70), in files/ of the workspace of each agent on the request."""

from __future__ import annotations

import re
from pathlib import Path

from .shared import Runtime, log

FOLDER = "files"
LONGEST_NAME = 150  # bytes. A file system takes 255


async def bring_files(rt: Runtime, request_id: str, workspace: Path) -> str:
    """Put the files that are not there yet in the workspace. Returns what to tell the agent, or nothing."""
    conversation = await rt.records.conversation(request_id)
    files = await rt.records.files(conversation) if conversation else []
    names: list[str] = []
    for file in files:
        name = _free_name(file.name, names)
        path = workspace / FOLDER / name
        try:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(await rt.records.file_content(conversation, file.id))
        except OSError as e:  # one bad file must not keep the agent from its work
            log.warning("could not put %s in the workspace of an agent on %s: %s", name, request_id, e)
            continue
        names.append(name)
    if not names:
        return ""
    return (
        f"Files that the person attached, oldest first: {', '.join(f'{FOLDER}/{name}' for name in names)}. Open those you need with Read, "
        "which also shows images and PDFs. Every agent on this request has them under the same names. Copy one into a repo only when it belongs there."
    )


def _free_name(name: str, taken: list[str]) -> str:
    """A safe name in one folder. Whoever attached it chose the name."""
    name = re.sub(r"[^\w.\- ]", "_", name).strip(". ").encode()[-LONGEST_NAME:].decode(errors="ignore") or "file"
    if re.fullmatch(r"(claude|agents)\b.*\.md", name, re.IGNORECASE):  # Claude would take it for the instructions of the folder
        name = f"attached-{name}"
    stem, dot, ending = name.rpartition(".")
    number, free = 2, name
    while free in taken:
        free, number = f"{stem}-{number}{dot}{ending}" if stem else f"{name}-{number}", number + 1
    return free

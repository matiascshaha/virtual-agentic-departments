"""The skills each agent's file lists (R10).

An entry is a folder in the department's skills/ folder, or a link to a folder in a GitHub repo. It
is one skill, or a folder of skills, which brings in all of them. The commit of every link is kept in
vd.lock, so a link gives the same files until someone runs `vd upgrade`.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import unquote

import yaml
from pydantic import BaseModel, Field

from ..git import run
from .config import AgentSpec, ConfigError, split_header

LOCK_FILE = "vd.lock"
LOCK_NOTE = "# Written by vd: the commit of each linked skill. Keep it in git. `vd upgrade` moves to newer commits.\n"
CACHE = Path.home() / ".cache" / "vdept" / "skills"
LINK_RE = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/tree/(.+?)/?$")
SHA = r"^[0-9a-f]{40}$"
NAME_RE = re.compile(r"^[\w.-]+$")
NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0"}
NOT_COPIED = shutil.ignore_patterns("__pycache__", ".git", ".env", ".env.*")


class SkillError(Exception):
    pass


class LockedSkill(BaseModel):
    commit: str = Field(pattern=SHA)
    path: str


async def gather(root: Path, agents: dict[str, AgentSpec], dest: Path, *, upgrade: bool = False) -> dict[str, str]:
    """Copy each agent's skills to dest/<agent>/skills/<name>/. Returns the links whose commit is new in vd.lock."""
    old = _read_lock(root)
    lock: dict[str, LockedSkill] = {}
    refs: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    for agent, spec in agents.items():
        for entry in dict.fromkeys(spec.header.skills):
            try:
                if entry.startswith("https://"):
                    repo, rest = _split_link(entry)
                    if entry not in lock:
                        lock[entry] = old[entry] if entry in old and not upgrade else await _resolve(repo, rest, refs)
                    source = await _fetch(repo, lock[entry].commit)
                    folder = source / lock[entry].path
                else:
                    source, folder = root / "skills", root / "agents" / entry
                for skill in _find(entry, folder, source):
                    _copy(skill, source, dest / agent / "skills")
            except SkillError as e:
                problems.append(f"agents/{agent}.md: {e}")
    if problems:
        raise SkillError("\n".join(problems))
    if lock != old:
        _write_lock(root, lock)
    return {link: locked.commit for link, locked in lock.items() if old.get(link) != locked}


def _find(entry: str, folder: Path, source: Path) -> list[Path]:
    """The skill in this folder, or every skill under it."""
    if not folder.resolve().is_relative_to(source.resolve()):
        raise SkillError(f"{entry!r} is outside the department's skills/ folder, or the linked repo")
    if (folder / "SKILL.md").is_file():
        return [folder]
    found = sorted(file.parent for file in folder.rglob("SKILL.md"))
    skills = [skill for skill in found if not any(parent in found for parent in skill.parents)]
    if not skills:
        raise SkillError(f"{entry!r} has no SKILL.md in it. Use a folder such as ../skills/deploy, or a link to a folder on GitHub")
    return skills


def _copy(skill: Path, source: Path, dest: Path) -> None:
    """Copy one skill. Symbolic links are refused: one in someone else's repo could bring private files from here into an image."""
    name = skill.parent.name if skill == source else skill.resolve().name
    if not NAME_RE.match(name):
        raise SkillError(f"the skill folder {name!r} must be named with letters, digits, dots and dashes")
    if any(path.is_symlink() for path in skill.rglob("*")):
        raise SkillError(f"the skill {name!r} contains symbolic links")
    try:
        header, _ = split_header((skill / "SKILL.md").read_text(), Path("SKILL.md"))
    except (ConfigError, UnicodeDecodeError):
        header = {}
    if not header.get("description"):
        raise SkillError(f"the skill {name!r} needs a description in the header of its SKILL.md. Without one, the agent never sees it")
    if (dest / name).exists():
        raise SkillError(f"two skills are named {name!r}")
    shutil.copytree(skill, dest / name, ignore=NOT_COPIED)


def _split_link(link: str) -> tuple[str, str]:
    match = LINK_RE.match(link)
    if match is None:
        raise SkillError(f"{link!r} is not a link to a folder, such as https://github.com/anthropics/skills/tree/main/skills/pdf")
    return match.group(1), unquote(match.group(2))


async def _resolve(repo: str, rest: str, refs: dict[str, dict[str, str]]) -> LockedSkill:
    """Split the end of a link into its branch, tag or commit and its folder, and find the commit."""
    first, _, path = rest.partition("/")
    if re.match(SHA, first):
        return LockedSkill(commit=first, path=path)
    if repo not in refs:
        refs[repo] = await _read_refs(repo)
    ref = max((ref for ref in refs[repo] if f"{rest}/".startswith(f"{ref}/")), key=len, default=None)
    if ref is None:
        raise SkillError(f"{rest!r} does not start with a branch or tag of {repo}")
    return LockedSkill(commit=refs[repo][ref], path=rest[len(ref) + 1 :])


async def _read_refs(repo: str) -> dict[str, str]:
    result = await run(["git", "ls-remote", "--heads", "--tags", _url(repo)], Path.cwd(), NO_PROMPT)
    if not result.ok:
        raise SkillError(f"cannot read {repo} on GitHub: {result.output.strip()[-300:]}")
    refs = dict(reversed(line.split("\t")) for line in result.output.splitlines() if "\t" in line)
    tags = {name.removeprefix("refs/tags/"): refs.get(f"{name}^{{}}", sha) for name, sha in refs.items() if name.startswith("refs/tags/")}
    heads = {name.removeprefix("refs/heads/"): sha for name, sha in refs.items() if name.startswith("refs/heads/")}
    return tags | heads


async def _fetch(repo: str, commit: str) -> Path:
    """A copy of the repo at one commit, kept for the next time."""
    dest = CACHE / repo / commit
    if dest.is_dir():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"{commit[:12]}-", dir=dest.parent))
    try:
        for step in (
            ["git", "init", "-q"],
            ["git", "fetch", "-q", "--depth", "1", _url(repo), commit],
            ["git", "checkout", "-q", "--detach", "FETCH_HEAD"],
        ):
            result = await run(step, tmp, NO_PROMPT)
            if not result.ok:
                raise SkillError(f"cannot fetch commit {commit[:12]} of {repo}: {result.output.strip()[-300:]}")
        try:
            tmp.rename(dest)
        except OSError:  # another vd command fetched it first
            if not dest.is_dir():
                raise
        return dest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _url(repo: str) -> str:
    return f"https://github.com/{repo.removesuffix('.git')}.git"


def _read_lock(root: Path) -> dict[str, LockedSkill]:
    path = root / LOCK_FILE
    if not path.is_file():
        return {}
    try:
        return {link: LockedSkill.model_validate(locked) for link, locked in (yaml.safe_load(path.read_text()) or {}).items()}
    except (yaml.YAMLError, ValueError, AttributeError) as e:
        raise SkillError(f"{LOCK_FILE} cannot be read. Restore it from git, or delete it to lock every link again: {e}") from e


def _write_lock(root: Path, lock: dict[str, LockedSkill]) -> None:
    path = root / LOCK_FILE
    if lock:
        path.write_text(LOCK_NOTE + yaml.safe_dump({link: locked.model_dump() for link, locked in sorted(lock.items())}))
    else:
        path.unlink(missing_ok=True)

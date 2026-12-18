"""The skills each agent's file lists (R10).

A skill is a folder in the department, or a link to a folder in a GitHub repo. `gather` copies
each agent's skills to .vdept/skills/<agent>/skills/<name>/, where its runner finds them. The
commit of every link is kept in vd.lock, so a link gives the same files until someone upgrades.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

import yaml
from pydantic import BaseModel

from ..git import run
from .config import AgentSpec

LOCK_FILE = "vd.lock"
LOCK_NOTE = "# Written by vd: the commit of each linked skill. Keep it in git. `vd build --upgrade` moves to newer commits.\n"
SKILLS_DIR = Path(".vdept") / "skills"
CACHE = Path.home() / ".cache" / "vdept" / "skills"
LINK_RE = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/tree/(.+?)/?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
NO_PROMPT = {"GIT_TERMINAL_PROMPT": "0"}


class SkillError(Exception):
    pass


class LockedSkill(BaseModel):
    commit: str
    path: str


def skills_of(root: Path, agent: str) -> Path | None:
    """The folder that holds this agent's gathered skills, in skills/<name>/."""
    folder = root / SKILLS_DIR / agent
    return folder if folder.is_dir() else None


async def gather(root: Path, agents: dict[str, AgentSpec], *, upgrade: bool = False, cache: Path | None = None) -> dict[str, str]:
    """Copy every agent's skills into place. Returns the links whose commit is new in vd.lock."""
    old = _read_lock(root)
    lock: dict[str, LockedSkill] = {}
    refs: dict[str, dict[str, str]] = {}
    problems: list[str] = []
    with tempfile.TemporaryDirectory(prefix="vdept-skills-") as tmp:
        for agent, spec in agents.items():
            for skill in dict.fromkeys(spec.header.skills):
                try:
                    if skill.startswith("https://"):
                        if skill not in lock:
                            lock[skill] = old[skill] if skill in old and not upgrade else await _resolve(skill, refs)
                        repo = LINK_RE.match(skill).group(1)
                        source = await _fetch(repo, lock[skill].commit, cache or CACHE)
                        folder = source / lock[skill].path
                    else:
                        source, folder = root, root / "agents" / skill
                    _copy(folder, source, Path(tmp) / agent / "skills", skill)
                except SkillError as e:
                    problems.append(f"agents/{agent}.md: {e}")
        if problems:
            raise SkillError("\n".join(problems))
        shutil.rmtree(root / SKILLS_DIR, ignore_errors=True)
        shutil.copytree(tmp, root / SKILLS_DIR)
    if lock != old:
        _write_lock(root, lock)
    return {link: locked.commit for link, locked in lock.items() if old.get(link) != locked}


def _copy(folder: Path, source: Path, dest: Path, skill: str) -> None:
    """Copy one skill. Symbolic links are refused: one in someone else's repo could bring private files from here into an image."""
    if not folder.resolve().is_relative_to(source.resolve()) or any(p.is_symlink() for p in folder.rglob("*")):
        raise SkillError(f"skill {skill!r} leads out of its repo or contains symbolic links")
    if not (folder / "SKILL.md").is_file():
        raise SkillError(f"skill {skill!r} has no SKILL.md. Use a folder such as ../skills/deploy, or a link to a folder on GitHub")
    target = dest / folder.resolve().name
    if target.exists():
        raise SkillError(f"two skills are named {target.name!r}")
    shutil.copytree(folder, target, ignore=shutil.ignore_patterns("__pycache__", ".git"))


async def _resolve(link: str, refs: dict[str, dict[str, str]]) -> LockedSkill:
    """Split a link into its branch or tag and its folder, and find the commit."""
    match = LINK_RE.match(link)
    if match is None:
        raise SkillError(f"{link!r} is not a link to a folder, such as https://github.com/anthropics/skills/tree/main/skills/pdf")
    repo, rest = match.groups()
    first, _, path = rest.partition("/")
    if SHA_RE.match(first) and path:
        return LockedSkill(commit=first, path=path)
    if repo not in refs:
        refs[repo] = await _read_refs(repo)
    ref = max((ref for ref in refs[repo] if rest.startswith(f"{ref}/")), key=len, default=None)
    if ref is None:
        raise SkillError(f"{link!r} names no branch or tag of {repo} followed by a folder")
    return LockedSkill(commit=refs[repo][ref], path=rest.removeprefix(f"{ref}/"))


async def _read_refs(repo: str) -> dict[str, str]:
    result = await run(["git", "ls-remote", "--heads", "--tags", _url(repo)], Path.cwd(), NO_PROMPT)
    if not result.ok:
        raise SkillError(f"cannot read {repo} on GitHub: {result.output.strip()[-300:]}")
    refs = dict(reversed(line.split("\t")) for line in result.output.splitlines() if "\t" in line)
    tags = {name.removeprefix("refs/tags/"): refs.get(f"{name}^{{}}", sha) for name, sha in refs.items() if name.startswith("refs/tags/")}
    heads = {name.removeprefix("refs/heads/"): sha for name, sha in refs.items() if name.startswith("refs/heads/")}
    return tags | heads


async def _fetch(repo: str, commit: str, cache: Path) -> Path:
    """A copy of the repo at one commit, kept for the next time."""
    dest = cache / repo / commit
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
        if not dest.is_dir():
            tmp.rename(dest)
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

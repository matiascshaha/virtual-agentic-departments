from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from ..git import repo_url, run

SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class CommonsError(Exception):
    pass


async def resolve(url: str, ref: str) -> str:
    """A tag or branch -> its commit. An exact commit is returned as is."""
    if SHA_RE.match(ref):
        return ref
    result = await run(
        ["git", "ls-remote", repo_url(url), f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"],
        Path.cwd(),
        {"GIT_TERMINAL_PROMPT": "0"},
    )
    if not result.ok:
        raise CommonsError(f"cannot reach the commons at {url}: {result.output.strip()[-300:]}")
    refs = dict(reversed(line.split("\t")) for line in result.output.strip().splitlines() if "\t" in line)
    for name in (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"):  # peeled tag first
        if name in refs:
            return refs[name]
    raise CommonsError(f"the commons at {url} has no tag or branch named {ref!r}")


async def fetch(url: str, sha: str, cache: Path) -> Path:
    """A read-only copy of the commons at one commit, cached by commit."""
    dest = cache / sha
    if (dest / "commons.yaml").is_file():
        return dest
    cache.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f"{sha[:12]}-", dir=cache))
    env = {"GIT_TERMINAL_PROMPT": "0"}
    try:
        shallow = [
            ["git", "init", "-q"],
            ["git", "fetch", "-q", "--depth", "1", repo_url(url), sha],
            ["git", "checkout", "-q", "--detach", "FETCH_HEAD"],
        ]
        ok = True
        for step in shallow:
            if not (await run(step, tmp, env)).ok:
                ok = False
                break
        if not ok:  # some servers refuse to serve a commit by id: clone, then check it out
            shutil.rmtree(tmp)
            tmp.mkdir()
            cloned = await run(["git", "clone", "-q", repo_url(url), "."], tmp, env)
            pinned = await run(["git", "checkout", "-q", "--detach", sha], tmp, env) if cloned.ok else cloned
            if not pinned.ok:
                raise CommonsError(f"cannot fetch commit {sha[:12]} of the commons at {url}: {pinned.output.strip()[-300:]}")
        if not (tmp / "commons.yaml").is_file():
            raise CommonsError(f"commit {sha[:12]} of {url} has no commons.yaml; is it a commons?")
        try:
            tmp.rename(dest)
        except OSError:  # another copy finished first: theirs is the same commit
            pass
        return dest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def verify(url: str, ref: str, wanted: dict[str, list[str]], cache: Path) -> tuple[str, list[str]]:
    """Resolve and fetch the commons, and report plugins that are not there.

    ``wanted`` maps where a plugin is named (project.yaml, an agent) to the names.
    Returns the commit and the problems.
    """
    sha = await resolve(url, ref)
    root = await fetch(url, sha, cache)
    problems = []
    for where, names in wanted.items():
        try:
            plugin_paths(root, names)
        except CommonsError as e:
            problems.append(f"{where}: {e}")
    return sha, problems


def claude_grants(plugin: Path) -> tuple[list[str], list[str]]:
    """What an agent may use from one built plugin in Claude Code: its skills (plugin:skill)
    and its MCP servers (the permission rule mcp__plugin_<plugin>_<server> covers every tool)."""
    name = plugin.name
    skills_dir = plugin / "skills"
    skills = [f"{name}:{p.name}" for p in sorted(skills_dir.iterdir()) if (p / "SKILL.md").is_file()] if skills_dir.is_dir() else []
    servers = []
    mcp_file = plugin / ".mcp.json"
    if mcp_file.is_file():
        servers = [f"mcp__plugin_{name}_{server}" for server in json.loads(mcp_file.read_text()).get("mcpServers", {})]
    return skills, servers


def plugin_paths(root: Path, names: list[str]) -> list[Path]:
    """The Claude Code plugin folders for these plugin names, in a fetched commons."""
    paths, missing = [], []
    for name in dict.fromkeys(names):
        path = root / "plugins" / name
        if (path / ".claude-plugin" / "plugin.json").is_file():
            paths.append(path)
        else:
            missing.append(name)
    if missing:
        available = sorted(p.name for p in (root / "plugins").iterdir() if p.is_dir()) if (root / "plugins").is_dir() else []
        raise CommonsError(f"the commons has no built plugin named {', '.join(missing)} (available: {', '.join(available) or 'none'})")
    return paths

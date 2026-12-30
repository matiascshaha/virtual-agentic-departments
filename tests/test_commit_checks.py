import logging
import shlex
import sys
from pathlib import Path

import pytest
from conftest import git, make_bare_repo

from vdept.department.config import Repo
from vdept.git import clone, install_commit_checks

CHECKS = f"""repos:
  - repo: local
    hooks:
      - id: no-bad-files
        name: no bad files
        language: fail
        entry: bad files are not allowed
        files: \\.bad$
      - id: lowercase
        name: lowercase
        language: system
        entry: "{shlex.quote(sys.executable)} lowercase.py"
        files: \\.txt$
"""

LOWERCASE = """import sys
from pathlib import Path

changed = False
for name in sys.argv[1:]:
    path = Path(name)
    if path.read_text() != path.read_text().lower():
        path.write_text(path.read_text().lower())
        changed = True
sys.exit(1 if changed else 0)
"""


async def checked_out(tmp_path: Path, files: dict[str, str]):
    bare = make_bare_repo(tmp_path, "app", {"README.md": "app\n", **files})
    repo = await clone(Repo(name="app", url=str(bare)), tmp_path / "work" / "app", "worker")
    await install_commit_checks(repo)
    return repo


@pytest.fixture
async def with_checks(tmp_path):
    return await checked_out(tmp_path, {".pre-commit-config.yaml": CHECKS, "lowercase.py": LOWERCASE})


async def test_a_commit_that_breaks_the_repos_checks_is_refused(with_checks):
    (with_checks.path / "notes.bad").write_text("x\n")
    await with_checks("add", "-A")
    refused = await with_checks("commit", "-q", "-m", "add notes", check=False)
    assert not refused.ok and "no bad files" in refused.output
    (with_checks.path / "notes.bad").unlink()
    (with_checks.path / "notes.md").write_text("x\n")
    await with_checks("add", "-A")
    assert (await with_checks("commit", "-q", "-m", "add notes", check=False)).ok


async def test_leftover_work_is_committed_once_the_checks_fixed_it(with_checks, caplog):
    caplog.set_level(logging.WARNING)
    (with_checks.path / "notes.txt").write_text("LOUD\n")
    assert await with_checks.commit_all("leftovers")
    assert git(with_checks.path, "show", "HEAD:notes.txt") == "loud\n"
    assert "without them" not in caplog.text


async def test_leftover_work_is_never_lost_to_the_checks(with_checks, caplog):
    caplog.set_level(logging.WARNING)
    (with_checks.path / "notes.bad").write_text("x\n")
    assert await with_checks.commit_all("leftovers")
    assert git(with_checks.path, "show", "HEAD:notes.bad") == "x\n"
    assert "committed without them" in caplog.text


async def test_a_repo_without_checks_gets_no_hook(tmp_path):
    repo = await checked_out(tmp_path, {})
    assert not (repo.path / ".git" / "hooks" / "pre-commit").exists()
    (repo.path / "notes.bad").write_text("x\n")
    assert await repo.commit_all("notes")


async def test_checks_that_cannot_be_installed_are_skipped(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    repo = await checked_out(tmp_path, {".pre-commit-config.yaml": "repos: [not, valid\n"})
    assert not (repo.path / ".git" / "hooks" / "pre-commit").exists()
    assert "commit checks are not used" in caplog.text


async def test_what_tools_leave_behind_is_never_committed(tmp_path):
    repo = await checked_out(tmp_path, {})
    for left in ("src/__pycache__/a.cpython-312.pyc", ".ruff_cache/x", "node_modules/left/index.js"):
        (repo.path / left).parent.mkdir(parents=True, exist_ok=True)
        (repo.path / left).write_text("x")
    assert not await repo.has_changes()
    (repo.path / "src" / "a.py").write_text("a = 1\n")
    await repo.commit_all("add a")
    assert (await repo("ls-files")).output.split() == ["README.md", "src/a.py"]

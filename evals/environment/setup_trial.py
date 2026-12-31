"""Set up one trial inside the sandbox (evals/README.md).

Each folder in REPOS becomes a bare repo on a local git server (/srv/git/<name>.git) with one
commit, next to an empty context repo, and the default department (`vd init`) is pointed at them.
The seed checkouts are deleted, so the agents see only what they clone. Prints the starting commit
of each repo's main as JSON. With a MODEL, every agent uses it instead of the one in its file.
With a FOLDER, the managers get the skill in it, on top of their own.

    python setup_trial.py REPOS [--shared-library NAME] [--model MODEL] [--manager-skill FOLDER]
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from importlib import resources
from pathlib import Path

import yaml

GIT = Path("/srv/git")
DEPT = Path("/srv/dept")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def bare_repo(name: str, files: Path | None) -> Path:
    remote = GIT / f"{name}.git"
    remote.mkdir(parents=True)
    git(remote, "init", "-q", "--bare", "-b", "main")
    seed = Path(tempfile.mkdtemp())
    if files:
        shutil.copytree(files, seed, dirs_exist_ok=True)
    else:
        (seed / "README.md").write_text(f"{name}\n")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=seed", "-c", "user.email=seed@evals", "commit", "-q", "-m", "Starting point")
    git(seed, "push", "-q", str(remote), "main")
    shutil.rmtree(seed)
    return remote


def set_header(agent_file: Path, change: Callable[[dict], dict]) -> None:
    """`change` gets the settings at the top of an agent's file, and returns the ones that differ."""
    _, header, body = agent_file.read_text().split("---\n", 2)
    settings = yaml.safe_load(header)
    agent_file.write_text(f"---\n{yaml.safe_dump(settings | change(settings), sort_keys=False)}---\n{body}")


def add_manager_skill(folder: Path) -> None:
    """One that the managers already have, by its folder's name, is replaced."""
    shutil.copytree(folder, DEPT / "skills" / folder.name)
    entry = f"../skills/{folder.name}"

    def with_it(settings: dict) -> dict:
        others = [skill for skill in settings.get("skills", []) if skill.rstrip("/").rsplit("/", 1)[-1] != folder.name]
        return {"skills": [*others, entry]}

    set_header(DEPT / "agents" / "manager.md", with_it)


def main(repos: Path, shared_library: str | None, model: str | None, manager_skill: Path | None) -> None:
    remotes = {folder.name: bare_repo(folder.name, folder) for folder in sorted(repos.iterdir())}
    context = bare_repo("context", None)
    with resources.as_file(resources.files("vdept") / "templates" / "department") as template:
        shutil.copytree(template, DEPT, dirs_exist_ok=True)
    project = yaml.safe_load((DEPT / "project.yaml").read_text().replace("__PROJECT__", "evals"))
    project["repos"] = [{"name": name, "url": str(url)} for name, url in {**remotes, "context": context}.items()]
    project["context_repo"] = "context"
    if shared_library:
        project["shared_library"] = shared_library
    project["channels"] = []
    (DEPT / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    if model:
        for agent_file in DEPT.glob("agents/*.md"):
            set_header(agent_file, lambda _: {"model": model})
    if manager_skill:
        add_manager_skill(manager_skill)
    shutil.rmtree(repos)
    print(json.dumps({name: git(remote, "rev-parse", "main") for name, remote in remotes.items()}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("repos", type=Path)
    parser.add_argument("--shared-library")
    parser.add_argument("--model")
    parser.add_argument("--manager-skill", type=Path)
    args = parser.parse_args()
    main(args.repos, args.shared_library, args.model, args.manager_skill)

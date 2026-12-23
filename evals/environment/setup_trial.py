"""Set up one trial inside the sandbox (evals/README.md).

Each folder in REPOS becomes a bare repo on a local git server (/srv/git/<name>.git) with one
commit, next to an empty context repo, and the default department (`vd init`) is pointed at them.
The seed checkouts are deleted, so the agents see only what they clone. Prints the starting commit
of each repo's main as JSON. With a MODEL, every agent uses it instead of the one in its file.

    python setup_trial.py REPOS [--shared-library NAME] [--model MODEL]
"""

import argparse
import json
import shutil
import subprocess
import tempfile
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


def set_model(agent_file: Path, model: str) -> None:
    _, header, body = agent_file.read_text().split("---\n", 2)
    header = yaml.safe_dump(yaml.safe_load(header) | {"model": model}, sort_keys=False)
    agent_file.write_text(f"---\n{header}---\n{body}")


def main(repos: Path, shared_library: str | None, model: str | None) -> None:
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
            set_model(agent_file, model)
    shutil.rmtree(repos)
    print(json.dumps({name: git(remote, "rev-parse", "main") for name, remote in remotes.items()}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("repos", type=Path)
    parser.add_argument("--shared-library")
    parser.add_argument("--model")
    args = parser.parse_args()
    main(args.repos, args.shared_library, args.model)

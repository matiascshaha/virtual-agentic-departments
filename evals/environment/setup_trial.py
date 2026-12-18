"""Set up one trial inside the sandbox (evals/README.md).

The task's repo becomes a bare repo on a local git server (/srv/git/app.git) with one
commit, next to an empty context repo, and the default department (`vd init`) is pointed
at them. The seed checkout is deleted, so the agents see only what they clone. Prints the
starting commit of main. With a MODEL, every agent uses it instead of the one in its file.

    python setup_trial.py TASK_REPO [MODEL]
"""

import shutil
import subprocess
import sys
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


def main(task_repo: str, model: str | None = None) -> None:
    app = bare_repo("app", Path(task_repo))
    context = bare_repo("context", None)
    with resources.as_file(resources.files("vdept") / "templates" / "department") as template:
        shutil.copytree(template, DEPT, dirs_exist_ok=True)
    project = yaml.safe_load((DEPT / "project.yaml").read_text().replace("__PROJECT__", "evals"))
    project["repos"] = [{"name": "app", "url": str(app)}, {"name": "context", "url": str(context)}]
    project["context_repo"] = "context"
    project["channels"] = []
    (DEPT / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False))
    if model:
        for agent_file in DEPT.glob("agents/*.md"):
            set_model(agent_file, model)
    shutil.rmtree(task_repo)
    print(git(app, "rev-parse", "main"))


if __name__ == "__main__":
    main(*sys.argv[1:])

from __future__ import annotations

from ..department.config import Project, Repo
from ..github import github_name


def reviewed_repos(project: Project) -> list[tuple[Repo, str]]:
    return [(repo, name) for repo in project.repos if repo.name != project.context_repo and (name := github_name(repo.url))]

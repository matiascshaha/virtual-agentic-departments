"""The central generated agent registry (R28).

Compiled once from the agent files and project.yaml; every agent reads the same
read-only copy. Agent data is never written anywhere else.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from pydantic import BaseModel

from .config import AgentSpec, Limits, Project, Route

REGISTRY_PATH = Path(".vdept") / "registry.json"


class AgentEntry(BaseModel):
    name: str
    kind: str
    purpose: str
    accepts: str
    model: str


class Registry(BaseModel):
    project: str
    agents: dict[str, AgentEntry]
    relationships: dict[str, list[str]] | None = None
    routes: list[Route] = []
    limits: Limits = Limits()

    def describe(self, name: str) -> AgentEntry | None:
        return self.agents.get(name)

    def managers(self) -> list[str]:
        return [a.name for a in self.agents.values() if a.kind == "manager"]

    def is_manager(self, role: str) -> bool:
        entry = self.agents.get(role)
        return bool(entry and entry.kind == "manager")


def compile_registry(project: Project, agents: dict[str, AgentSpec]) -> Registry:
    entries = {
        name: AgentEntry(
            name=name,
            kind=spec.header.kind,
            purpose=spec.header.purpose,
            accepts=spec.header.accepts,
            model=spec.header.model,
        )
        for name, spec in sorted(agents.items())
        if name in project.agents
    }
    relationships = None
    if project.relationships is not None:
        relationships = {r.agent: list(r.can_message) for r in project.relationships}
    return Registry(
        project=project.project,
        agents=entries,
        relationships=relationships,
        routes=project.routes,
        limits=project.limits,
    )


def write_registry(root: Path, registry: Registry) -> Path:
    path = root / REGISTRY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        file.write(json.dumps(registry.model_dump(by_alias=True), indent=2) + "\n")
    Path(file.name).chmod(0o444)
    Path(file.name).replace(path)  # in one step, so two vd commands at once cannot collide
    return path


def read_registry(root: Path) -> Registry:
    return Registry.model_validate_json((root / REGISTRY_PATH).read_text())

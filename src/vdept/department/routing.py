"""Deterministic routes (R21) and optional relationships (R24, R29).

The same configuration and the same result always produce the same route.
"""

from __future__ import annotations

from .config import Route
from .registry import Registry

HUMAN = "human"


def resolve_route(routes: list[Route], from_role: str, status: str) -> str | None:
    """Return the role a finished result goes to, or None for the task's reply_to.

    The first matching rule wins.
    """
    for rule in routes:
        if rule.from_ == from_role and rule.on == status:
            return rule.to
    return None


def can_message(registry: Registry, sender: str, target: str) -> bool:
    """Whether ``sender`` may message ``target``.

    With no relationships defined, any agent can message any agent or a person. When they
    are defined, an agent with an entry may message only the targets it lists; an agent
    with no entry stays unrestricted.
    """
    if target != HUMAN and target not in registry.agents:
        return False
    if registry.relationships is None:
        return True
    allowed = registry.relationships.get(sender)
    if allowed is None:
        return True
    return target in allowed

"""What an agent remembers between runs (R32), kept in the records (R48).

The Claude Agent SDK mirrors each entry of a session to a session store after every model turn, and loads it again to
resume on any machine. One store serves one run of one agent, and saves only while that run still holds the agent's
lock, so a machine that lost it cannot tangle the memory of the agent another machine now is.
"""

from __future__ import annotations

from typing import Any

from ..messages.naming import session_id
from .base import MAIN, Lock, Records


class AgentSession:
    def __init__(self, records: Records, lock: Lock):
        self.records, self.lock = records, lock
        self.id = session_id(lock.agent_id)

    def _part(self, key: dict[str, Any]) -> str:
        if key["session_id"] != self.id:
            raise ValueError(f"session {key['session_id']} is not the session of {self.lock.agent_id}")
        return key.get("subpath") or MAIN

    async def append(self, key: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        await self.records.save_session(self.lock, self._part(key), entries)

    async def load(self, key: dict[str, Any]) -> list[dict[str, Any]] | None:
        return await self.records.load_session(self.lock.agent_id, self._part(key))

    async def exists(self) -> bool:
        """Whether there is a prompt to resume from. Claude Code notes other things first, and refuses to resume from those alone."""
        entries = await self.records.load_session(self.lock.agent_id, MAIN) or []
        return any(entry.get("type") == "user" for entry in entries)

    async def has_prompt(self, prompt: str) -> bool:
        """Whether this was said to the agent before, as a prompt."""
        for entry in await self.records.load_session(self.lock.agent_id, MAIN) or []:
            content = (entry.get("message") or {}).get("content") if entry.get("type") == "user" else None
            texts = [content] if isinstance(content, str) else [block.get("text") for block in content or []]
            if prompt in texts:
                return True
        return False

    async def cost_usd(self) -> float:
        """What Claude Code counts for the session so far. It notes this in the session at the end of each run."""
        entries = await self.records.load_session(self.lock.agent_id, MAIN) or []
        return next((entry["totalCostUSD"] for entry in reversed(entries) if entry.get("type") == "cost-state"), 0.0)

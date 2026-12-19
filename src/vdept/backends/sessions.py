"""Session store adapter (R32): keeps each agent's working context between runs.

Implements the Claude Agent SDK's SessionStore protocol (append and load) on top of the
backend's blob store (the NATS object store, or memory in tests). Sessions are keyed by a
stable id derived from the agent's id, so an agent resumes wherever it runs; the agent's
lock stops two copies from loading the same session.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from typing import Any

from .base import BlobStore


class BlobSessionStore:
    def __init__(self, blobs: BlobStore):
        self.blobs = blobs
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @staticmethod
    def _name(key: dict[str, Any]) -> str:
        return f"sessions/{key['session_id']}/{key.get('subpath') or 'main'}.jsonl"

    async def append(self, key: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        name = self._name(key)
        async with self._locks[name]:
            existing = await self.blobs.get(name) or b""
            seen = {json.loads(line).get("uuid") for line in existing.splitlines() if line.strip()}
            seen.discard(None)
            new_lines = []
            for entry in entries:
                uid = entry.get("uuid")
                if uid is not None and uid in seen:
                    continue
                if uid is not None:
                    seen.add(uid)
                new_lines.append(json.dumps(entry, separators=(",", ":")))
            if new_lines:
                await self.blobs.put(name, existing + ("\n".join(new_lines) + "\n").encode())

    async def load(self, key: dict[str, Any]) -> list[dict[str, Any]] | None:
        data = await self.blobs.get(self._name(key))
        if not data:
            return None
        return [json.loads(line) for line in data.splitlines() if line.strip()]

    async def cost_usd(self, session_id: str) -> float:
        """What Claude Code counts for the session so far. It notes this in the session at the end of each run."""
        entries = await self.load({"session_id": session_id}) or []
        return next((entry["totalCostUSD"] for entry in reversed(entries) if entry.get("type") == "cost-state"), 0.0)

    async def exists(self, session_id: str) -> bool:
        return bool(await self.blobs.get(self._name({"session_id": session_id})))

"""Calls to GitHub, as the reviewer's GitHub App or with a person's token.

Not through `gh`, as the agents' calls are (github.py): the reviewer looks every minute at every repo that installed it, each with its own
token, and GitHub does not count asking again for what has not changed.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from ..github import GitHubError
from ..github_app import API, App, GitHubAppError

TIMEOUT = aiohttp.ClientTimeout(total=60)
RENEW_BEFORE = 10 * 60  # a token lasts an hour, and a review that starts now has to be able to use it for a while
NEEDS = {"checks": "write", "contents": "read", "metadata": "read", "pull_requests": "write"}

Json = Any
Token = Callable[[], Awaitable[str]]


class InvalidForGitHub(GitHubError):
    pass


class GitHub:
    """What one login can see. ``token`` is asked before each call, because an App's token lasts an hour."""

    def __init__(self, session: aiohttp.ClientSession, token: Token | None, api: str = API):
        self.session, self.token, self.api = session, token, api
        self.seen: dict[str, tuple[str, Json, str]] = {}  # answers by address: GitHub does not count asking again for what has not changed

    async def get(self, path: str) -> Json:
        return (await self._get(path))[0]

    async def every_page(self, path: str, key: str = "") -> list[Json]:
        """``key`` is where the list is, when the answer is not the list itself."""
        found: list[Json] = []
        while path:
            answer, path = await self._get(path)
            found += answer[key] if key else answer
        return found

    async def post(self, path: str, body: Json) -> Json:
        return (await self._send("POST", path, body))[0]

    async def patch(self, path: str, body: Json) -> Json:
        return (await self._send("PATCH", path, body))[0]

    async def graphql(self, query: str, **variables: Any) -> Json:
        answer = await self.post("graphql", {"query": query, "variables": variables})
        if answer.get("errors"):
            raise GitHubError("; ".join(error.get("message", "unknown error") for error in answer["errors"]))
        return answer["data"]

    async def _get(self, path: str) -> tuple[Json, str]:
        etag, body, following = self.seen.get(path, ("", None, ""))
        answer, headers = await self._send("GET", path, headers={"If-None-Match": etag} if etag else {})
        if headers is None:
            return body, following
        following = headers["next"]
        if headers["etag"]:
            self.seen[path] = (headers["etag"], answer, following)
        return answer, following

    async def _send(
        self, method: str, path: str, body: Json = None, headers: dict[str, str] | None = None
    ) -> tuple[Json, dict[str, str] | None]:
        """The answer and what its headers say, or no headers when nothing has changed."""
        url = path if path.startswith("http") else f"{self.api}/{path}"
        sent = {"Accept": "application/vnd.github+json", **(headers or {})}
        if self.token:
            sent["Authorization"] = f"Bearer {await self.token()}"
        try:
            async with self.session.request(method, url, json=body, headers=sent, timeout=TIMEOUT) as response:
                if response.status == 304:
                    return None, None
                if response.ok:
                    following = str(response.links.get("next", {}).get("url", ""))
                    return await response.json(), {"etag": response.headers.get("ETag", ""), "next": following}
                problem = (await response.text())[:500]
        except (aiohttp.ClientError, TimeoutError) as e:
            raise GitHubError(f"GitHub did not answer {method} {path}: {e or type(e).__name__}") from e
        kind = InvalidForGitHub if response.status == 422 else GitHubError
        raise kind(f"GitHub refused {method} {path}: {problem} (HTTP {response.status})")


@dataclass(frozen=True)
class Installation:
    account: str
    github: GitHub
    missing: list[str]  # the permissions that the App needs and does not have there


class Installations:
    """The accounts that installed the reviewer's App, each with a token of its own."""

    def __init__(self, session: aiohttp.ClientSession, app: App, api: str = API):
        self.app, self.session, self.api = app, session, api
        self.as_app = GitHub(session, self._login, api)
        self.known: dict[int, GitHub] = {}

    async def who_am_i(self) -> tuple[int, str]:
        """The App's id, and the name it posts with."""
        found = await self.as_app.get("app")
        return found["id"], f"{found['slug']}[bot]"

    async def all(self) -> list[Installation]:
        found = []
        for each in await self.as_app.every_page("app/installations?per_page=100"):
            if each.get("suspended_at"):
                continue
            number, granted = each["id"], each["permissions"]
            if number not in self.known:
                self.known[number] = GitHub(self.session, self._tokens(number), self.api)
            missing = [f"{name}: {level}" for name, level in NEEDS.items() if granted.get(name) not in (level, "write")]
            found.append(Installation(each["account"]["login"], self.known[number], missing))
        return found

    async def _login(self) -> str:
        try:
            return self.app.login()
        except GitHubAppError as e:
            raise GitHubError(str(e)) from e

    def _tokens(self, installation: int) -> Token:
        token, ends = "", 0.0

        async def current() -> str:
            nonlocal token, ends
            if time.time() > ends - RENEW_BEFORE:
                asked = {"permissions": NEEDS}
                token = (await self.as_app.post(f"app/installations/{installation}/access_tokens", asked))["token"]
                ends = time.time() + 3600
            return token

        return current

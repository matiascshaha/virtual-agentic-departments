"""Working as a GitHub App (R54): one-hour tokens for the project's repos or organization, made from the App's private key.

`vd github-token` runs outside the agents' containers and holds the key. It keeps a fresh token in a file, or in a cluster in a secret
that the agents' pods mount as a file. The containers get it read-only, and `gh` in the images reads the file at every call, so work
longer than an hour goes on.
For an organization it also creates the repos that managers ask for (R52).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import jwt

from .cluster import ClusterSecret
from .files import replace_file

log = logging.getLogger(__name__)

API = "https://api.github.com"
APP_ID, APP_KEY = "VD_GITHUB_APP_ID", "VD_GITHUB_APP_KEY"
TOKEN_FILE = "VD_GITHUB_TOKEN_FILE"  # where the images' gh finds the token
TOKEN_KEY = "token"  # its name in a cluster's secret, and so of the file in the pods
# A token gets these and nothing else, however much the App may do.
PERMISSIONS = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "checks": "read",
    "statuses": "read",
    "actions": "read",
}
# To create repos, which only managers may (R52). Every agent can read the token above, so it does not have this right: a manager asks
# `vd github-token`. The older right for it, administration, can also delete repos and take the protection off a main branch.
CREATING = {"repository_creation": "write", "contents": "write"}
RENEW_AFTER = 30 * 60  # a token lasts an hour, so a renewal can fail for half an hour before work stops
RETRY_AFTER = 60
LOOK_EVERY = 30  # short sleeps against the wall clock: a computer that slept has a token that is too old
TIMEOUT = aiohttp.ClientTimeout(total=30)


class GitHubAppError(Exception):
    pass


@dataclass(frozen=True)
class App:
    id: str
    key: str  # the private key, in PEM

    def login(self) -> str:
        """The App's own login, good for a few minutes. It only serves to ask for tokens."""
        now = int(time.time())
        try:
            return jwt.encode({"iss": self.id, "iat": now - 60, "exp": now + 9 * 60}, self.key, algorithm="RS256")
        except (ValueError, TypeError, jwt.PyJWTError) as e:
            raise GitHubAppError(
                "The GitHub App's key is not a private key. It must hold the whole .pem file, with its first and last line."
            ) from e


async def make_token(app: App, repos: Sequence[str], api: str = API, org: str | None = None) -> str:
    """A token for only these repos (`owner/name`), which must belong to one owner. With ``org`` it covers whatever the App is installed
    on in that organization, new repos too, and never anything else."""
    if org is None and len({repo.split("/")[0].lower() for repo in repos}) != 1:
        raise GitHubAppError(f"One token covers the repos of one GitHub account or organization, not {', '.join(repos) or 'none'}.")
    async with _session(app.login()) as session:
        installation = await _installation(session, api, org, repos)
        if org and installation["repository_selection"] != "all":
            log.warning("the App is installed on selected repos of %s only, so VD does not see the others, nor new ones", org)
        return await _make_token(session, installation, PERMISSIONS, api, None if org else repos)


async def create_repo(app: App, org: str, name: str, description: str, api: str = API) -> None:
    """A new private repo in the organization, with a README, so that work on it can start."""
    async with _session(await _token_to_create(app, org, api)) as session:
        await _ask(session, "POST", f"{api}/orgs/{org}/repos", new_repo(name, description))


async def create_context_repo(app: App, org: str, name: str, api: str = API) -> bool:
    """Whether there was none yet."""
    async with _session(await _token_to_create(app, org, api)) as session:
        try:
            async with session.get(f"{api}/repos/{org}/{name}") as response:
                if response.status != 404:
                    return False
        except (aiohttp.ClientError, TimeoutError) as e:
            raise GitHubAppError(f"GitHub did not answer: {e or type(e).__name__}") from e
        await _ask(session, "POST", f"{api}/orgs/{org}/repos", new_repo(name, "The plans and requirements of the department's agents"))
        return True


def new_repo(name: str, description: str) -> dict[str, Any]:
    """Private, because nothing scans a change for secrets yet (R58). A person can make it public."""
    return {"name": name, "description": description, "private": True, "auto_init": True}


def _session(token: str) -> aiohttp.ClientSession:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    return aiohttp.ClientSession(headers=headers, timeout=TIMEOUT, trust_env=True)


async def _token_to_create(app: App, org: str, api: str) -> str:
    async with _session(app.login()) as session:
        return await _make_token(session, await _installation(session, api, org), CREATING, api)


async def _installation(session: aiohttp.ClientSession, api: str, org: str | None, repos: Sequence[str] = ()) -> dict[str, Any]:
    installation = await _ask(session, "GET", f"{api}/orgs/{org}/installation" if org else f"{api}/repos/{repos[0]}/installation")
    if org and (account := installation["account"]["login"]).lower() != org.lower():
        raise GitHubAppError(f"GitHub gave the App's installation on {account}, not on {org}.")
    return installation


async def _make_token(
    session: aiohttp.ClientSession, installation: dict[str, Any], permissions: dict[str, str], api: str, repos: Sequence[str] | None = None
) -> str:
    granted = installation["permissions"]
    if missing := [f"{name}: {level}" for name, level in permissions.items() if granted.get(name) not in (level, "write")]:
        raise GitHubAppError(f"The GitHub App lacks permissions: {', '.join(missing)}. Add them, then accept them on the installation.")
    asked = {"permissions": permissions} | ({"repositories": [repo.split("/")[1] for repo in repos]} if repos else {})
    return (await _ask(session, "POST", f"{api}/app/installations/{installation['id']}/access_tokens", asked))["token"]


async def _ask(session: aiohttp.ClientSession, method: str, url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        async with session.request(method, url, json=body) as response:
            if response.ok:
                return await response.json()
            problem = (await response.text())[:300]
    except (aiohttp.ClientError, TimeoutError) as e:
        raise GitHubAppError(f"GitHub did not answer: {e or type(e).__name__}") from e
    hint = {
        401: f" Check that {APP_ID} and {APP_KEY} belong to the same App.",
        404: " Install the App there.",
        422: " Install the App on every repo of the project.",
    }.get(response.status, "")
    if url.endswith("/repos"):  # creating one
        hint = " Is the name taken, also by an archived repo?" if response.status == 422 else ""
    raise GitHubAppError(f"GitHub answered {response.status} to {method} {url}: {problem}{hint}")


async def answer_new_repo(asked: bytes, app: App, org: str, to: Path | ClusterSecret, api: str = API) -> bytes:
    """What a manager gets when it asks for a repo: nothing, or the problem. The token is renewed, so it covers the new repo."""
    try:
        wanted = json.loads(asked)
        await create_repo(app, org, wanted["name"], wanted["description"], api)
        log.info("created github.com/%s/%s", org, wanted["name"])
        await write_token(app, [], to, api, org)
    except (GitHubAppError, OSError, ValueError, KeyError, TypeError) as e:
        log.warning("could not create a repo: %s", e)
        return str(e or type(e).__name__).encode()
    return b""


async def write_token(app: App, repos: Sequence[str], to: Path | ClusterSecret, api: str = API, org: str | None = None) -> None:
    token = await make_token(app, repos, api, org)
    if isinstance(to, Path):
        replace_file(to, token, mode=0o600)
    else:
        await to.write(TOKEN_KEY, token)


async def renew_forever(app: App, repos: Sequence[str], to: Path | ClusterSecret, api: str = API, org: str | None = None) -> None:
    """Replace the token before it ends. A failed try is logged and repeated."""
    due = time.time() + RENEW_AFTER
    while True:
        await asyncio.sleep(LOOK_EVERY)
        if time.time() < due:
            continue
        try:
            await write_token(app, repos, to, api, org)
            due = time.time() + RENEW_AFTER
        except (GitHubAppError, OSError) as e:
            log.warning("no new GitHub token, trying again in %s seconds: %s", RETRY_AFTER, e)
            due = time.time() + RETRY_AFTER

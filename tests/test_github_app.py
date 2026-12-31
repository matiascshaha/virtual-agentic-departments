"""Working as a GitHub App (R54): tokens for the project's repos only, kept fresh in a file."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import jwt
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from typer.testing import CliRunner

from vdept import github_app
from vdept.cli import app as cli
from vdept.cluster import ClusterSecret
from vdept.deploy import images
from vdept.github_app import (
    CREATING,
    PERMISSIONS,
    App,
    GitHubAppError,
    answer_new_repo,
    create_context_repo,
    make_token,
    renew_forever,
    write_token,
)

PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = PRIVATE.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
).decode()
APP = App("42", PEM)


class FakeGitHub:
    def __init__(self) -> None:
        self.granted = PERMISSIONS | {"metadata": "read", "repository_creation": "write"}
        self.asked: list[dict] = []
        self.failures = 0
        self.account, self.selection = "Acme", "all"
        self.url = ""
        self.repos: dict[str, dict] = {}

    def _check_login(self, request: web.Request) -> None:
        login = request.headers["Authorization"].removeprefix("Bearer ")
        assert jwt.decode(login, PRIVATE.public_key(), algorithms=["RS256"])["iss"] == "42"

    async def installation(self, request: web.Request) -> web.Response:
        self._check_login(request)
        if self.failures:
            self.failures -= 1
            return web.json_response({"message": "try later"}, status=502)
        if request.match_info["repo"] == "elsewhere":
            return web.json_response({"message": "Not Found"}, status=404)
        return web.json_response({"id": 7, "permissions": self.granted})

    async def on_organization(self, request: web.Request) -> web.Response:
        self._check_login(request)
        account = {"login": self.account, "type": "Organization"}
        return web.json_response({"id": 7, "account": account, "repository_selection": self.selection, "permissions": self.granted})

    async def repo(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == f"Bearer token-{len(self.asked)}"
        return web.json_response({}, status=200 if request.match_info["repo"] in self.repos else 404)

    async def new_repo(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == f"Bearer token-{len(self.asked)}"
        assert self.asked[-1] == {"permissions": CREATING}
        body = await request.json()
        if body["name"] in self.repos:
            return web.json_response({"message": "name already exists on this account"}, status=422)
        self.repos[body["name"]] = body
        return web.json_response(body, status=201)

    async def token(self, request: web.Request) -> web.Response:
        self._check_login(request)
        self.asked.append(await request.json())
        return web.json_response({"token": f"token-{len(self.asked)}"}, status=201)


@pytest.fixture
async def github():
    fake = FakeGitHub()
    app = web.Application()
    app.router.add_get("/repos/{owner}/{repo}/installation", fake.installation)
    app.router.add_get("/orgs/{org}/installation", fake.on_organization)
    app.router.add_get("/repos/{owner}/{repo}", fake.repo)
    app.router.add_post("/orgs/{org}/repos", fake.new_repo)
    app.router.add_post("/app/installations/7/access_tokens", fake.token)
    async with TestServer(app) as server:
        fake.url = str(server.make_url("")).rstrip("/")
        yield fake


async def test_a_token_covers_only_the_projects_repos_and_what_agents_need(github):
    assert await make_token(APP, ["me/api", "me/web"], github.url) == "token-1"
    assert github.asked == [{"repositories": ["api", "web"], "permissions": PERMISSIONS}]


async def test_a_token_for_an_organization_covers_what_the_app_is_installed_on_there(github, caplog):
    assert await make_token(APP, [], github.url, org="acme") == "token-1"
    assert github.asked == [{"permissions": PERMISSIONS}], "without a list, so new repos are in it too"
    assert not caplog.messages
    github.selection = "selected"
    await make_token(APP, ["acme/api"], github.url, org="acme")
    assert "repositories" not in github.asked[-1] and "installed on selected repos of acme only" in caplog.text


async def test_a_token_for_another_account_is_refused(github):
    github.account = "somebody"
    with pytest.raises(GitHubAppError, match="on somebody, not on acme"):
        await make_token(APP, [], github.url, org="acme")
    assert github.asked == []


async def test_a_repo_is_created_with_a_token_that_no_agent_gets(github, tmp_path):
    file = tmp_path / "token"

    async def ask(name: str) -> str:
        wanted = json.dumps({"name": name, "description": "Invoices"}).encode()
        return (await answer_new_repo(wanted, APP, "acme", file, github.url)).decode()

    assert await ask("billing") == ""
    assert github.repos == {"billing": {"name": "billing", "description": "Invoices", "private": True, "auto_init": True}}
    assert file.read_text() == "token-2" and github.asked == [{"permissions": CREATING}, {"permissions": PERMISSIONS}]
    assert not {"repository_creation", "administration"} & PERMISSIONS.keys()
    assert "name already exists" in await ask("billing")
    del github.granted["repository_creation"]
    assert "lacks permissions: repository_creation: write" in await ask("web")
    assert (await answer_new_repo(b"nonsense", APP, "acme", file, github.url)) != b""
    assert list(github.repos) == ["billing"]


async def test_the_context_repo_is_created_once(github):
    assert await create_context_repo(APP, "acme", "vd-context", github.url)
    assert github.repos["vd-context"]["private"]
    assert not await create_context_repo(APP, "acme", "vd-context", github.url)


async def test_a_missing_permission_is_named(github):
    github.granted = github.granted | {"issues": "read"}
    del github.granted["checks"]
    with pytest.raises(GitHubAppError, match="issues: write, checks: read"):
        await make_token(APP, ["me/api"], github.url)
    assert github.asked == []


async def test_a_repo_without_the_app_is_explained(github):
    with pytest.raises(GitHubAppError, match="Install the App there"):
        await make_token(APP, ["me/elsewhere"], github.url)


async def test_repos_of_two_owners_are_refused(github):
    with pytest.raises(GitHubAppError, match="one GitHub account"):
        await make_token(APP, ["me/api", "you/api"], github.url)


async def test_a_bad_key_is_explained_without_showing_it(github):
    with pytest.raises(GitHubAppError, match="whole .pem file") as e:
        await make_token(App("42", "half-a-key"), ["me/api"], github.url)
    assert "half-a-key" not in str(e.value)


async def test_the_token_is_replaced_and_a_failed_try_is_repeated(github, tmp_path, monkeypatch):
    file, now, seen = tmp_path / "token", [1000.0], []

    async def sleep(seconds: float) -> None:
        now[0] += seconds
        seen.append((now[0] - 1000, file.read_text()))
        if len(seen) > 70:
            raise InterruptedError

    await write_token(APP, ["me/api"], file, github.url)
    assert file.stat().st_mode & 0o777 == 0o600
    github.failures = 1
    monkeypatch.setattr(github_app.time, "time", lambda: now[0])
    monkeypatch.setattr(github_app.asyncio, "sleep", sleep)
    monkeypatch.setattr(App, "login", lambda self: jwt.encode({"iss": self.id}, self.key, algorithm="RS256"))
    with pytest.raises(InterruptedError):
        await renew_forever(APP, ["me/api"], file, github.url)
    assert [next(at for at, token in seen if token == f"token-{n}") for n in (1, 2)] == [30, 30 * 60 + 60 + 30]


def test_the_command_says_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.delenv(github_app.APP_ID, raising=False)
    monkeypatch.setenv(github_app.APP_KEY, "x")
    result = CliRunner().invoke(cli, ["github-token", "--to", str(tmp_path / "token"), "-p", str(tmp_path)])
    assert result.exit_code == 1 and f"Set {github_app.APP_ID}:" in result.output


def test_gh_in_the_images_reads_the_newest_token_at_every_call(tmp_path):
    real = tmp_path / "real-gh"
    real.write_text('#!/bin/sh\necho "$GH_TOKEN $*"\n')
    wrapper = tmp_path / "gh"
    wrapper.write_text(images.GH.replace("/usr/bin/gh", str(real)))
    for script in (real, wrapper):
        script.chmod(0o755)
    file = tmp_path / "token"

    def call(token_file: Path | str) -> subprocess.CompletedProcess[str]:
        env = os.environ | {"GH_TOKEN": "shared", github_app.TOKEN_FILE: str(token_file)}
        return subprocess.run([str(wrapper), "pr", "list"], env=env, capture_output=True, text=True, check=False)

    for token in ("first", "second"):
        file.write_text(token)
        assert call(file).stdout == f"{token} pr list\n"
    assert call("").stdout == "shared pr list\n"  # no App: GH_TOKEN, as before
    assert call(tmp_path / "none").returncode == 1  # never falls back to another identity


def test_the_wrapper_comes_before_the_real_gh():
    with images.base_context() as (ctx, _):
        assert "COPY gh /usr/local/bin/gh" in (ctx / "Dockerfile").read_text()
        assert (ctx / "gh").read_text() == images.GH


async def test_in_a_cluster_the_token_goes_into_a_secret(github, tmp_path):
    written = []

    async def patch(request: web.Request) -> web.Response:
        written.append((request.path, request.headers["Authorization"], await request.json()))
        return web.json_response({}, status=200 if request.path.endswith("/demo-github-token") else 403)

    (tmp_path / "namespace").write_text("agents")
    (tmp_path / "token").write_text("the-pods-own")
    kubernetes = web.Application()
    kubernetes.router.add_patch("/{path:.*}", patch)
    async with TestServer(kubernetes) as server:
        api = str(server.make_url("")).rstrip("/")
        await write_token(APP, ["me/api"], ClusterSecret("demo-github-token", api, tmp_path), github.url)
        with pytest.raises(OSError, match="Kubernetes answered 403 to writing the secret other"):
            await write_token(APP, ["me/api"], ClusterSecret("other", api, tmp_path), github.url)
    path, login, body = written[0]
    assert (path, login) == ("/api/v1/namespaces/agents/secrets/demo-github-token", "Bearer the-pods-own")
    assert body == {"data": {"token": base64.b64encode(b"token-1").decode()}}


@pytest.mark.parametrize("places", [[], ["--to", "token", "--to-secret", "token"]])
def test_the_command_needs_one_place_for_the_token(tmp_path, monkeypatch, places):
    monkeypatch.setenv(github_app.APP_ID, "42")
    monkeypatch.setenv(github_app.APP_KEY, "x")
    result = CliRunner().invoke(cli, ["github-token", "-p", str(tmp_path), *places])
    assert result.exit_code == 1 and "Say where to keep the token" in result.output

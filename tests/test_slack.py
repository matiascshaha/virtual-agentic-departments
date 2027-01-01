"""People write to the department in Slack (R31, R47). Slack is a small local server here, reached with its real client."""

from __future__ import annotations

import asyncio
import functools
import json
import time
from contextlib import asynccontextmanager

import pytest
import yaml
from aiohttp import web
from conftest import make_backend, make_runtime
from slack_sdk.errors import SlackApiError
from test_flow import TIMEOUT, running
from typer.testing import CliRunner

from vdept.channels import slack
from vdept.channels.terminal import send_request
from vdept.cli import app
from vdept.records.base import PERSON, Message

DONE = "## Success criteria\n\n- [x] review: ok\n"


class FakeSlack:
    """One workspace, T1, where the app is the user UBOT."""

    def __init__(self):
        self.posts: list[dict] = []
        self.refuse: list[str] = []  # errors for the next posts
        self.confirmed: list[str] = []
        self.earlier: list[dict] = []  # what a thread already holds
        self.scopes = "chat:write,reactions:write,files:read"
        self.reactions: dict[str, list[str]] = {}  # by the message's time
        self.files: dict[str, bytes | None] = {}  # None is one that the app may not read
        self.shared: list[tuple[str, str, str, bytes]] = []  # channel, thread, name and content of what the app put there
        self.refuse_files = ""  # an error for them
        self.hold_files: asyncio.Event | None = None  # until it is set, Slack gives none of them
        self.deleted: list[str] = []
        self.sessions: list[dict] = []  # what the app said about them
        self.address = ""
        self.history: dict[str, list[dict]] = {}  # of a channel, newest first
        self.channels: dict[str, dict] = {}  # what Slack says about them
        self.said: dict[str, list[dict]] | None = None  # by channel, oldest first, once a test wants Slack to remember what was said
        self.whispers: list[dict] = []  # what only one person sees
        self._changed = asyncio.Condition()
        self._socket: web.WebSocketResponse | None = None
        self._sent = 0

    async def api(self, request: web.Request) -> web.Response:
        method, token = request.match_info["method"], request.headers.get("Authorization", "")
        if "bad" in token:
            return web.json_response({"ok": False, "error": "invalid_auth"})
        if method == "auth.test":
            return web.json_response(
                {"ok": True, "team_id": "T1", "user_id": "UBOT", "url": "https://acme.slack.com/"}, headers={"X-OAuth-Scopes": self.scopes}
            )
        if method == "apps.connections.open":
            return web.json_response({"ok": True, "url": str(request.url.with_path("/socket").with_scheme("ws"))})
        if self.said is not None and method in ("conversations.replies", "conversations.history"):
            return web.json_response(self._read(method, request.query))
        if method == "conversations.replies":
            return web.json_response({"ok": True, "messages": self.earlier} if self.earlier else {"ok": False, "error": "thread_not_found"})
        if method == "conversations.info":
            return web.json_response({"ok": True, "channel": self.channels.get(request.query["channel"], {})})
        if method == "conversations.history":
            return web.json_response({"ok": True, "messages": self.history[request.query["channel"]]})
        sent = dict(request.query) | dict(await request.json() if request.content_type == "application/json" else await request.post())
        if method == "files.getUploadURLExternal":
            if self.refuse_files:
                return web.json_response({"ok": False, "error": self.refuse_files})
            id_ = f"F{len(self.files) + 1}"
            self.files[id_] = b""
            return web.json_response({"ok": True, "file_id": id_, "upload_url": f"{self.address}/upload/{id_}"})
        if method == "files.completeUploadExternal":
            done = json.loads(sent["files"]) if isinstance(sent["files"], str) else sent["files"]
            self.shared += [(sent["channel_id"], sent["thread_ts"], file["title"], self.files[file["id"]]) for file in done]
            await self._tell()
            return web.json_response({"ok": True, "files": done})
        if method == "files.info":
            return web.json_response({"ok": False, "error": "file_not_found"})
        if method.startswith("reactions."):
            on_message = self.reactions.setdefault(sent["timestamp"], [])
            if method == "reactions.remove" and sent["name"] not in on_message:
                return web.json_response({"ok": False, "error": "no_reaction"})
            if method == "reactions.add" and sent["name"] in on_message:
                return web.json_response({"ok": False, "error": "already_reacted"})
            (on_message.append if method == "reactions.add" else on_message.remove)(sent["name"])
        elif method == "agents.sessions.setStatus":
            self.sessions.append(sent)
        elif method == "chat.update":
            next(post for post in self.posts if post["ts"] == sent["ts"]).update(sent)
        elif method == "chat.delete":
            self.deleted.append(sent["ts"])
        elif method == "chat.postEphemeral":
            known = [*self.posts, *(message for said in (self.said or {}).values() for message in said)]
            if "thread_ts" not in sent or any(message.get("thread_ts") == sent["thread_ts"] for message in known):
                self.whispers.append(sent)  # Slack shows it in a thread only when that has an answer already
        else:
            assert method == "chat.postMessage"
            if self.refuse:
                return web.json_response({"ok": False, "error": self.refuse.pop(0)})
            self.posts.append(sent | {"ts": f"9.{len(self.posts)}" if self.said is None else f"{time.time():.6f}"})
            self._keep(sent["channel"], {"text": sent.get("text", ""), "user": "UBOT", "bot_id": "B1"} | self.posts[-1])
        await self._tell()
        return web.json_response({"ok": True, "ts": sent.get("ts") or sent.get("timestamp") or self.posts[-1]["ts"]})

    def _keep(self, channel: str, message: dict) -> None:
        if self.said is not None:
            self.said.setdefault(channel, []).append(message)

    def _read(self, method: str, query) -> dict:
        """As Slack does it: a channel newest first and without the answers in its threads, a thread oldest first."""
        said, latest = self.said.get(query["channel"], []), float(query.get("latest") or "inf")
        if method == "conversations.replies":
            found = [message for message in said if query["ts"] in (message["ts"], message.get("thread_ts"))]
            return {"ok": True, "messages": found} if found else {"ok": False, "error": "thread_not_found"}
        oldest, start, most = float(query.get("oldest") or 0), int(query.get("cursor") or 0), int(query.get("limit", 100))
        found = [m for m in said if m.get("thread_ts") in (None, m["ts"]) and oldest < float(m["ts"]) <= latest][::-1]
        more = {"response_metadata": {"next_cursor": str(start + most)}} if start + most < len(found) else {}
        return {"ok": True, "messages": found[start : start + most]} | more

    async def file(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"] == "Bearer xoxb-1"
        if self.hold_files:
            await self.hold_files.wait()
        content = self.files[request.match_info["id"]]
        return web.Response(body=content) if content else web.Response(text="<html>Sign in</html>", content_type="text/html")

    async def upload(self, request: web.Request) -> web.Response:
        self.files[request.match_info["id"]] = await request.read()
        return web.Response(text="OK")

    async def change(self, ts: str, before: str, now: str | None, *, channel: str = "D1", thread: str | None = None, **extra) -> None:
        """A person changes a message, or deletes it when ``now`` is None."""
        edited = extra.pop("edited", f"{ts}9")
        self._sent += 1
        envelope = f"envelope-{self._sent}"
        for message in (self.said or {}).get(channel, []):
            if message["ts"] == ts:
                message.update({"text": now} if now else {"text": "This message was deleted.", "subtype": "tombstone", "user": "USLACKBOT"})
        was = {"type": "message", "user": "U1", "text": before, "ts": ts} | ({"thread_ts": thread} if thread else {}) | extra
        event = {
            "type": "message",
            "channel": channel,
            "channel_type": "im" if channel.startswith("D") else "channel",
            "previous_message": was,
        }
        event |= {"subtype": "message_changed" if now else "message_deleted", "ts": edited}
        event |= {"message": was | {"text": now, "edited": {"user": "U1", "ts": edited}}} if now else {}
        await self.until(lambda: self._socket)
        await self._socket.send_json({"type": "events_api", "envelope_id": envelope, "payload": {"event": event}})
        await self.until(lambda: envelope in self.confirmed)

    def attach(self, name: str, content: bytes | None) -> dict:
        id_ = f"F{len(self.files) + 1}"
        self.files[id_] = content
        return {"id": id_, "name": name, "size": len(content or b""), "url_private_download": f"{self.address}/files/{id_}"}

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        self._socket = web.WebSocketResponse()
        await self._socket.prepare(request)
        await self._tell()
        async for message in self._socket:
            self.confirmed.append(message.json()["envelope_id"])
            await self._tell()
        return self._socket

    async def _tell(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    async def until(self, condition) -> None:
        async with asyncio.timeout(TIMEOUT), self._changed:
            await self._changed.wait_for(condition)

    async def say(self, text: str, ts: str, *, channel: str = "D1", thread: str | None = None, **extra) -> None:
        """A person writes something. Returns once the adapter has confirmed it."""
        self._sent += 1
        envelope = f"envelope-{self._sent}"
        kind = "im" if channel.startswith("D") else "channel"
        event = {"type": "message", "channel": channel, "channel_type": kind, "user": "U1", "team": "T1", "text": text, "ts": ts}
        event |= ({"thread_ts": thread} if thread else {}) | extra
        self._keep(channel, {key: value for key, value in event.items() if key not in ("channel", "channel_type")})
        await self.until(lambda: self._socket)
        await self._socket.send_json({"type": "events_api", "envelope_id": envelope, "payload": {"event": event}})
        await self.until(lambda: envelope in self.confirmed)

    async def tap(self, post: dict, label: str, user: str = "U1") -> None:
        """A person taps a button."""
        self._sent += 1
        found = [b.get("accessory") or next((e for e in b.get("elements", []) if _label(e) == label), None) for b in post["blocks"]]
        button = next(button for button in found if button and _label(button) == label)
        payload = {
            "type": "block_actions",
            "user": {"id": user, "team_id": "T1"},
            "container": {"channel_id": post["channel"], "message_ts": post["ts"], "thread_ts": post["thread_ts"]},
            "actions": [{"action_id": button["action_id"], "value": button["value"], "text": button["text"]}],
            "message": {"text": post["text"], "blocks": post["blocks"]},
        }
        await self._socket.send_json({"type": "interactive", "envelope_id": f"envelope-{self._sent}", "payload": payload})

    async def join(self, channel: str, user: str = "UBOT", **extra) -> None:
        """Someone is added to a channel."""
        self._sent += 1
        envelope, event = f"envelope-{self._sent}", {"type": "member_joined_channel", "user": user, "channel": channel, "channel_type": "C"}
        event |= extra
        await self.until(lambda: self._socket)
        await self._socket.send_json({"type": "events_api", "envelope_id": envelope, "payload": {"event": event}})
        await self.until(lambda: envelope in self.confirmed)

    async def press_stop(self, channel: str, thread: str) -> None:
        """The Stop button that Slack shows itself, for an agent."""
        self._sent += 1
        event = {"type": "agent_session_stopped", "channel": channel, "thread_ts": thread, "user": "U1", "streaming_message_ts": []}
        await self._socket.send_json({"type": "events_api", "envelope_id": f"envelope-{self._sent}", "payload": {"event": event}})

    def texts(self, thread: str) -> list[str]:
        """What was said in a thread, without the checklists."""
        said = [post for post in self.posts if post.get("thread_ts") == thread and not _is_checklist(post)]
        return [post.get("markdown_text") or _markdown(post) for post in said]

    def checklists(self, thread: str) -> list[str]:
        there = [post for post in self.posts if post.get("thread_ts") == thread and post["ts"] not in self.deleted]
        return [post["blocks"][0]["text"]["text"] for post in there if _is_checklist(post)]


def _label(element: dict) -> str | None:
    text = element.get("text")
    return text.get("text") if isinstance(text, dict) else None


def _is_checklist(post: dict) -> bool:
    return "blocks" in post and not any(block["type"] == "markdown" for block in post["blocks"])


def _markdown(post: dict) -> str:
    return next(block["text"] for block in post["blocks"] if block["type"] == "markdown")


@pytest.fixture
async def workspace(monkeypatch):
    fake = FakeSlack()
    server = web.Application()
    server.router.add_route("*", "/api/{method}", fake.api)
    server.router.add_get("/socket", fake.socket)
    server.router.add_get("/files/{id}", fake.file)
    server.router.add_post("/upload/{id}", fake.upload)
    runner = web.AppRunner(server, shutdown_timeout=0.1)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    address = f"http://127.0.0.1:{runner.addresses[0][1]}/api/"
    monkeypatch.setattr(slack, "AsyncWebClient", functools.partial(slack.AsyncWebClient, base_url=address))
    monkeypatch.setattr(slack, "FOLLOW_SECONDS", 0.05)
    fake.address = address.removesuffix("/api/")
    yield fake
    await runner.cleanup()


@pytest.fixture(params=["memory", "real"])
async def backend(request):
    b = await make_backend(request, request.param)
    yield b
    await b.close()


@asynccontextmanager
async def connected(rt):
    channel, client = await slack.connect(rt.backend, rt.project, rt.registry.managers(), "manager", "xoxb-1", "xapp-1")
    delivering = asyncio.ensure_future(channel.run_forever())
    try:
        yield channel
    finally:
        delivering.cancel()
        await asyncio.gather(delivering, return_exceptions=True)
        await client.close()


async def manager(request, call):
    """Asks which currency, then finishes."""
    if "A person sent a new request" in request.prompt:
        await call("message_human", text="Which currency?", expects_reply=True)
        return "waiting"
    await call("update_plan", markdown=DONE)
    return await call("finish", status="done", summary="Payments work" + (", in euros" if "euros" in request.prompt else ""))


async def test_a_request_its_question_and_its_result_stay_in_one_thread(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Add payments &amp; <https://a.example/x|refunds>", "1.0")
        await workspace.until(lambda: "Which currency?" in workspace.texts("1.0"))
        await workspace.say("In euros", "1.1", thread="1.0")
        await workspace.until(lambda: "Payments work, in euros" in workspace.texts("1.0"))
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"], "1.1": ["white_check_mark"]})
    [request] = (await backend.records.overview()).requests
    assert request.text == "Add payments & https://a.example/x"
    assert _is_checklist(workspace.posts[0]) and "demo" in workspace.posts[0]["text"], "the first answer names the project (R57)"
    assert workspace.checklists("1.0") == ["*Done* in demo"]
    assert {post["channel"] for post in workspace.posts} == {"D1"}


async def test_what_was_said_while_the_adapter_was_down_is_posted_when_it_is_back(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with connected(rt):
        await workspace.say("Add payments", "1.0")
    async with running(rt, ["manager"]):
        async with asyncio.timeout(TIMEOUT):
            while not await backend.bus.pull(rt.names.humans_outbox, "another-reader", 0.1):
                pass
    assert "Which currency?" not in workspace.texts("1.0")
    async with connected(rt):
        await workspace.until(lambda: "Which currency?" in workspace.texts("1.0"))
    count = len(workspace.posts)
    async with connected(rt):
        await workspace.say("Add refunds", "2.0")
    assert len(workspace.posts) == count + 1, "what was posted is not posted again"


async def test_a_message_that_slack_sends_again_counts_once(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await asyncio.gather(*(workspace.say("Add payments", "1.0") for _ in range(3)))
        for _ in range(2):
            await workspace.say("In euros", "1.1", thread="1.0")
    [request] = (await backend.records.overview()).requests
    assert len(workspace.posts) == 1
    boss = await backend.records.first_manager(request.id)
    mail = [await backend.bus.pull(rt.names.mailbox(boss.id), rt.names.mailbox_consumer(boss.id), 0.3) for _ in range(2)]
    assert mail[0] and mail[1] is None


async def test_a_request_from_inside_a_thread_brings_what_was_said_before(department, workspace, backend):
    """So an answer to something an agent posted by itself makes sense to whoever gets it."""
    rt, _ = make_runtime(department, {}, backend=backend)
    workspace.earlier = [
        {"ts": "1.0", "user": "UBOT", "text": "Main is broken. Fix it?" + " It is long." * 1000},
        {"ts": "1.1", "user": "U1", "text": "yes"},
    ]
    async with connected(rt):
        await workspace.say("yes", "1.1", thread="1.0")
        workspace.earlier = []
        await workspace.say("<@UBOT> and this?", "2.1", thread="2.0", channel="C1")
        await workspace.say("Add payments", "3.0")
    texts = {request.text for request in (await backend.records.overview()).requests}
    assert "yes\n\nEarlier in this Slack thread, for context only:\n- VD: Main is broken. Fix it?" + " It is long." * 1000 in texts
    assert any(text.startswith("and this?") and "did not let VD read" in text for text in texts)
    assert "Add payments" in texts


async def test_in_a_channel_a_request_starts_with_a_mention_and_goes_on_without(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("Lunch?", "1.0", channel="C1")
        await workspace.say("Sure", "1.1", channel="C1", thread="1.0")
        assert (await backend.records.overview()).requests == []
        await workspace.say("<@UBOT> Add payments", "2.0", channel="C1")
        await workspace.say("In euros", "2.1", channel="C1", thread="2.0")
    [request] = (await backend.records.overview()).requests
    assert request.text == "Add payments"
    message = await backend.records.get_message("msg-C1-2.1")
    assert (message.text, message.request_id) == ("In euros", request.id)


@pytest.mark.parametrize(
    "extra", [{"bot_id": "B1"}, {"subtype": "message_changed"}, {"subtype": "channel_join"}, {"team": "T2"}, {"user_team": "T2"}]
)
async def test_only_people_in_the_workspace_start_requests(department, workspace, extra):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Add payments", "1.0", **extra)
    assert (await rt.records.overview()).requests == []


async def test_an_answer_reaches_the_agent_that_asked(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Add payments", "1.0")
        [request] = (await rt.records.overview()).requests
        boss = await rt.records.first_manager(request.id)
        await workspace.say(f"{boss.id}: In euros", "1.1", thread="1.0")
        await workspace.say("manager-0000000000: In dollars", "1.2", thread="1.0")
    assert (await rt.records.get_message("msg-D1-1.1")).text == "In euros"
    assert (await rt.records.get_message("msg-D1-1.2")).text == "manager-0000000000: In dollars", "no such agent here, so it is text"


def test_only_agents_other_than_the_manager_are_named():
    question = dict(type="human.question", request_id="req-1", from_="worker", to="human", reply_to="worker-1")
    env = slack.Envelope(**question, payload={"text": "Which key?", "expects_reply": True})
    assert slack.render(env, is_manager=True) == "Which key?"
    assert slack.render(env, is_manager=False).startswith("`worker-1` (worker): Which key?")
    assert slack.render(env, is_manager=False).endswith("start your message in this thread with `worker-1:`")


async def test_an_app_without_the_permission_does_not_drop_files_silently(department, workspace):
    rt, _ = make_runtime(department, {})
    workspace.scopes = "chat:write"
    async with connected(rt):
        await workspace.say("", "1.0", subtype="file_share", files=[{"id": "F1"}])
        assert (await rt.records.overview()).requests == [] and "can't open files" in workspace.texts("1.0")[0]
        await workspace.say("Build this", "2.0", subtype="file_share", files=[{"id": "F1"}])
    assert len((await rt.records.overview()).requests) == 1 and "only passed on the text" in workspace.texts("2.0")[0]
    assert workspace.reactions == {}


async def test_the_person_is_told_when_a_message_cannot_be_saved(department, workspace, monkeypatch):
    rt, _ = make_runtime(department, {})

    async def broken(*_):
        raise OSError("no database")

    async with connected(rt):
        monkeypatch.setattr(rt.records, "latest_request", broken)
        await workspace.say("Add payments", "1.0")
    assert "Please send it again" in workspace.texts("1.0")[0]


async def test_a_post_that_fails_is_tried_again_unless_the_place_is_gone(department, workspace, monkeypatch):
    monkeypatch.setattr(slack, "MAX_RETRY_SECONDS", 0.05)
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Add payments", "1.0")
        [request] = (await rt.records.overview()).requests
        boss = await rt.records.first_manager(request.id)

        async def tell(text: str) -> None:
            await rt.send_saved(await rt.records.add_message(Message(request.id, boss.id, PERSON, text)))

        workspace.refuse = ["internal_error", "ratelimited"]
        await tell("first")
        await workspace.until(lambda: "first" in workspace.texts("1.0"))
        workspace.refuse = ["is_archived"]
        await tell("second")
        await tell("third")
        await workspace.until(lambda: "third" in workspace.texts("1.0"))
    assert "second" not in workspace.texts("1.0")


async def test_requests_from_a_terminal_are_not_posted(department, workspace):
    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt, ["manager"]), connected(rt):
        await send_request(rt.backend, rt.names, "manager", "Add refunds", conversation="terminal:mac:/a")
        await workspace.say("Add payments", "1.0")
        await workspace.until(lambda: "Which currency?" in workspace.texts("1.0"))
    assert {post["thread_ts"] for post in workspace.posts} == {"1.0"}


@pytest.mark.parametrize("tokens", [("xoxb-bad", "xapp-1"), ("xoxb-1", "xapp-bad")])
async def test_a_refused_token_stops_at_once(department, workspace, tokens):
    rt, _ = make_runtime(department, {})
    with pytest.raises(SlackApiError, match="invalid_auth"):
        await asyncio.wait_for(slack.connect(rt.backend, rt.project, ["manager"], "manager", *tokens), TIMEOUT)


def test_long_text_is_split_at_the_end_of_a_line():
    assert slack.split("short") == ["short"]
    assert slack.split("aaaa\nbbbb\ncc", 10) == ["aaaa\nbbbb", "cc"]
    assert slack.split("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]


def test_vd_slack_says_what_is_missing(department, monkeypatch):
    for name in (slack.BOT_TOKEN, slack.APP_TOKEN):
        monkeypatch.delenv(name, raising=False)
    without = CliRunner().invoke(app, ["slack", "-p", str(department)])
    assert without.exit_code == 1 and "no Slack channel" in without.output
    project = yaml.safe_load((department / "project.yaml").read_text())
    (department / "project.yaml").write_text(yaml.safe_dump(project | {"channels": [{"adapter": "slack", "target": "manager"}]}))
    result = CliRunner().invoke(app, ["slack", "-p", str(department)])
    assert result.exit_code == 1 and "SLACK_BOT_TOKEN and SLACK_APP_TOKEN" in result.output
    assert "https://api.slack.com/apps?new_app=1&manifest_yaml=display_information%3A" in result.output

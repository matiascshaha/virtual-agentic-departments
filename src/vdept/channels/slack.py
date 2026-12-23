"""The Slack channel adapter (R31): a person writes to the department in Slack, and gets its answers there.

A thread is a conversation (R47): a new message starts a request, and what is written in its thread goes to that
request's manager. Slack is reached with Socket Mode, a connection that the adapter opens itself, so it needs no
public address and runs the same on a laptop as in a cluster.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
from collections.abc import Collection
from importlib import resources
from urllib.parse import quote

from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode.aiohttp import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.web.async_client import AsyncWebClient

from ..backends.base import Backend, Delivery
from ..department.config import Project
from ..messages.envelope import Envelope
from ..messages.naming import Names
from ..records.describe import first_line
from .backlog import BacklogCommands, after_the_word, parse
from .terminal import send_reply, send_request

BOT_TOKEN, APP_TOKEN = "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"
CONSUMER = "channel-slack"  # its place in the human outbox, so a restart loses nothing
MAX_TEXT = 12_000  # characters in one Slack message with Markdown
MAX_EARLIER = 50  # messages of a thread that a new request brings along
MAX_RETRY_SECONDS = 300
FROM_PEOPLE = {None, "file_share", "thread_broadcast"}  # other kinds are edits, joins and the like
GONE = {"channel_not_found", "is_archived", "not_in_channel", "cannot_reply_to_message"}  # trying again does not help
TO_OPEN = "slack-channel:"  # then a channel id: the conversation of a request that started by itself (R39, R61) until its first message opens a thread

log = logging.getLogger("vdept")


def create_app_url() -> str:
    """Slack's page for making the app, filled in with what this adapter needs."""
    manifest = (resources.files("vdept.channels") / "slack-manifest.yaml").read_text()
    return f"https://api.slack.com/apps?new_app=1&manifest_yaml={quote(manifest, safe='')}"


class SlackChannel:
    """One Slack workspace, connected to one manager role."""

    def __init__(
        self, backend: Backend, project: Project, managers: Collection[str], target: str, web: AsyncWebClient, team: str, bot: str
    ):
        self.backend, self.names, self.managers, self.target = backend, Names(project.project), managers, target
        self.backlog = BacklogCommands(backend, project, managers)
        self.web, self.team, self.bot = web, team, bot
        self._one_at_a_time = asyncio.Lock()  # Slack sends a message again when we are slow, also while we handle it

    # --- from Slack to the department ---

    async def on_request(self, client: SocketModeClient, request: SocketModeRequest) -> None:
        """Slack sends what we do not confirm again, so confirm only once it is saved, or the person was told that it is not."""
        if request.type == "events_api":
            await self.receive(request.payload.get("event") or {})
        await client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))

    async def receive(self, event: dict) -> None:
        if event.get("type") != "message" or event.get("subtype") not in FROM_PEOPLE or event.get("bot_id") or not event.get("user"):
            return
        channel, thread = event["channel"], event.get("thread_ts") or event["ts"]
        try:
            async with self._one_at_a_time:
                answer = await self._pass_on(event, channel, thread)
        except Exception:
            log.exception("could not pass on a Slack message")
            answer = "This did not reach the department, so nobody is working on it. Please send it again."
        if answer:
            await self._post(channel, thread, answer)

    async def _pass_on(self, event: dict, channel: str, thread: str) -> str | None:
        """Save the message and send it. Returns what to tell the person."""
        conversation = f"slack:{self.team}:{channel}:{thread}"
        request_id = await self.backend.records.latest_request(conversation)
        mention, in_thread = f"<@{self.bot}>", event["ts"] != thread
        is_about_goal = in_thread and any(goal.conversation == conversation for goal in await self.backend.records.goals())
        if request_id is None and not is_about_goal and event.get("channel_type") != "im" and mention not in event.get("text", ""):
            return None  # people talking to each other
        if {event.get("team"), event.get("user_team")} - {None, self.team}:
            return "I only take requests from people in this workspace."
        text = plain(event.get("text", "").replace(mention, ""))
        note = "I cannot open files yet, so I only passed on the text." if event.get("files") else ""
        if not text:
            return "I cannot open files yet. Please write what you need." if note else "What would you like the department to do?"
        words = after_the_word(text)
        if words is not None and (parse(words) or request_id is None):
            its_thread = f"{TO_OPEN}{channel}" if in_thread else conversation  # each goal gets a thread of its own
            answer = await self.backlog.answer(parse(words), its_thread, source=f"msg-{channel}-{event['ts']}")
            return answer and f"{answer} {note}".strip()
        if is_about_goal and request_id is None:
            if goal := await self.backend.records.add_to_goal(conversation, text, f"msg-{channel}-{event['ts']}"):
                return f"Added to goal {goal.number}. {note}".strip()
            request_id = await self.backend.records.latest_request(conversation)  # it has just started
        if request_id is None:
            earlier = await self._earlier(channel, thread, event["ts"]) if in_thread else []
            opening = earlier[0].get("text", "") if earlier else ""
            was_for_us = event.get("channel_type") == "im" or mention in opening
            if was_for_us and after_the_word(plain(opening.replace(mention, ""))) is not None:
                return f"This thread is about the backlog, so nothing started. {self.backlog.help()}"
            text += _as_context(earlier)
            request_id = await send_request(self.backend, self.names, self.target, text, "slack", conversation)
            started = f"Started `{request_id}` for {self.names.project}. Write in this thread to add something or to answer a question."
            return f"{started} {note}".strip()
        message_id = f"msg-{channel}-{event['ts']}"
        if event["ts"] == thread or await self.backend.records.get_message(message_id):
            return None  # Slack sent it again
        to, text = await self._addressee(request_id, text)
        await send_reply(self.backend, self.names, self.managers, to, text, message_id)
        return note or None

    async def _earlier(self, channel: str, thread: str, ts: str) -> list[dict] | None:
        """What was said in a thread before the message in it that starts a request, such as a post it answers. None if Slack refuses."""
        try:
            answer = await self.web.conversations_replies(channel=channel, ts=thread, latest=ts, limit=MAX_EARLIER)
        except SlackApiError as e:
            log.warning("slack: could not read the earlier messages of a thread: %s", e)
            return None
        return [message for message in answer["messages"] if message["ts"] != ts]

    async def _addressee(self, request_id: str, text: str) -> tuple[str, str]:
        """The request's manager, or the agent of this request whose id the message starts with."""
        if match := re.match(r"`?([\w-]+)`?:\s*(.+)", text, re.DOTALL):
            agent = await self.backend.records.get_agent(match[1])
            if agent and agent.request_id == request_id:
                return agent.id, match[2]
        return request_id, text

    # --- from the department to Slack ---

    async def deliver_forever(self) -> None:
        while True:
            try:
                delivery = await self.backend.bus.pull(self.names.humans_outbox, CONSUMER, timeout=2)
                if delivery is not None:
                    await self.deliver(delivery)
            except Exception:
                log.exception("slack: unexpected error; continuing")
                await asyncio.sleep(1)

    async def deliver(self, delivery: Delivery) -> None:
        """Post one message from the outbox in its thread. It stays in the outbox until Slack has it."""
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            log.error("slack: dropping a message that is not a valid envelope")
            return await delivery.ack()
        conversation = await self.backend.records.conversation(env.request_id) or ""
        if not conversation.startswith((f"slack:{self.team}:", TO_OPEN)):
            return await delivery.ack()  # another channel's
        channel, _, thread = conversation.removeprefix(TO_OPEN).removeprefix(f"slack:{self.team}:").partition(":")
        manager = await self.backend.records.first_manager(env.request_id)
        try:
            thread = thread or await self._open_thread(channel, env.request_id)
            await self._post(channel, thread, render(env, is_manager=env.reply_to == manager.id))
        except SlackApiError as e:
            if e.response["error"] in GONE:
                log.error(
                    "slack: cannot post in %s any more (%s), so a message of %s is dropped", channel, e.response["error"], env.request_id
                )
                return await delivery.ack()
            await self._later(delivery, e, int(e.response.headers.get("Retry-After", 0)))
        except Exception as e:
            await self._later(delivery, e)
        else:
            await delivery.ack()

    async def _open_thread(self, channel: str, request_id: str) -> str:
        """A thread for a request that no person's message started. What people write in it goes to that request."""
        [request] = (await self.backend.records.overview(request_id)).requests
        text = (
            f"`{request_id}` of {self.names.project} started by itself: {first_line(request.text, 200)}\n\n"
            "Write in this thread to add something or to answer a question."
        )
        thread = (await self.web.chat_postMessage(channel=channel, markdown_text=text))["ts"]
        await self.backend.records.set_conversation(request_id, f"slack:{self.team}:{channel}:{thread}")
        return thread

    async def _later(self, delivery: Delivery, error: Exception, at_least: int = 0) -> None:
        delay = max(at_least, min(5 * 2 ** min(delivery.num_delivered - 1, 10), MAX_RETRY_SECONDS))
        log.warning("slack: could not post a message; trying again in %s s: %s", delay, error)
        await delivery.nak(delay)

    async def _post(self, channel: str, thread: str, text: str) -> None:
        for part in split(text):
            await self.web.chat_postMessage(channel=channel, thread_ts=thread, markdown_text=part, unfurl_links=False)


def _as_context(earlier: list[dict] | None) -> str:
    if earlier is None:
        return "\n\n(This was written in a Slack thread whose earlier messages could not be read.)"
    said = [f"- {message.get('user', 'an app')}: {plain(message.get('text', ''))}" for message in earlier]
    return "\n\nEarlier in this Slack thread, for context only:\n" + "\n".join(said) if said else ""


def plain(text: str) -> str:
    """What the person typed: Slack wraps links in <...|...> and escapes &, < and >."""
    return html.unescape(re.sub(r"<((?:https?|mailto):[^|>]+)(?:\|[^>]*)?>", r"\1", text)).strip()


def render(env: Envelope, is_manager: bool) -> str:
    """A message for the person, in Markdown. The manager is who they talk to, so only other agents are named."""
    who = "" if is_manager else f"`{env.reply_to}` ({env.from_}): "
    if env.type != "human.question":
        return f"{who}**{env.type.removeprefix('task.').capitalize()}.** {env.payload.get('summary', '')}"
    text = who + env.payload.get("text", "")
    if env.payload.get("expects_reply") and not is_manager:
        text += f"\n\nTo answer, start your message in this thread with `{env.reply_to}:`"
    return text


def split(text: str, size: int = MAX_TEXT) -> list[str]:
    """Parts that fit in one Slack message, cut at the end of a line where there is one."""
    parts = []
    while len(text) > size:
        cut = text.rfind("\n", 1, size) if "\n" in text[1:size] else size
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*parts, text]


async def connect(
    backend: Backend, project: Project, managers: Collection[str], target: str, bot_token: str, app_token: str
) -> tuple[SlackChannel, SocketModeClient]:
    """Check both tokens and start listening. Raises SlackApiError when Slack refuses one."""
    web = AsyncWebClient(token=bot_token)
    me = await web.auth_test()
    channel = SlackChannel(backend, project, managers, target, web, me["team_id"], me["user_id"])
    client = SocketModeClient(app_token=app_token, web_client=web)
    try:
        client.wss_uri = await client.issue_new_wss_url()  # connect() would try a refused token forever
        client.socket_mode_request_listeners.append(channel.on_request)
        await client.connect()
    except BaseException:
        await client.close()
        raise
    return channel, client

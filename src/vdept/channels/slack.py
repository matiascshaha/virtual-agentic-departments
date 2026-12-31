"""The Slack channel adapter (R31): a person writes to the department in Slack, and gets its answers there.

A thread is a conversation (R47): a new message starts a request, and what is written in its thread goes to that
request's manager. Slack is reached with Socket Mode, a connection that the adapter opens itself, so it needs no
public address and runs the same on a laptop as in a cluster.

What needs a permission that an older app does not have is left out until the app has it: reactions, files, buttons and agent mode.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from collections.abc import Awaitable, Collection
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
from ..records.base import Routine
from ..records.describe import first_line, open_questions
from ..runtime.routines import run_of, start_routines, when
from . import at_a_glance, slack_checklist
from .backlog import BacklogCommands, after_the_word, parse
from .slack_files import fetch, share
from .terminal import send_reply, send_request

BOT_TOKEN, APP_TOKEN = "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"
CONSUMER = "channel-slack"  # its place in the human outbox, so a restart loses nothing
MOST_FALLBACK = 3_000  # characters of a message with blocks, for its notification
MAX_TEXT = 12_000  # characters in one Slack message with Markdown
MAX_EARLIER = 50  # messages of a thread that a new request brings along
MAX_RETRY_SECONDS = 300
FROM_PEOPLE = {None, "file_share", "thread_broadcast"}  # other kinds are edits, joins and the like
GONE = {"channel_not_found", "is_archived", "not_in_channel", "cannot_reply_to_message"}  # trying again does not help
FOLLOW_SECONDS = 5  # between looks at the requests whose checklist is open
ROUTINE_SECONDS = 30  # between looks at which routines are due
SEEN, FINISHED = "eyes", "white_check_mark"  # reactions on the person's message
CAN_REACT, CAN_READ_FILES, CAN_SEND_FILES = "reactions:write", "files:read", "files:write"  # permissions that came later than the rest
IS_AGENT = "assistant:write"  # the app is declared as an agent, so Slack shows its threads as sessions with a state
SESSION_STATES = {"working": "processing", "blocked": "suspended"}  # by the checklist's. Any other is "active": nothing is going on
RENEW_SECONDS = 30 * 60  # Slack takes a session that says "processing" for an hour as over
ANSWER = "answer"  # how the ids of the buttons under a question begin
STOP_WORDS = r"(?:please\s+)?stop(?:\s+(?:it|this|now|work|the work|everything|please))*[\s.!]*"
STOPPED = "Stopped. What was built so far is kept. Write here when you want it to go on, or do something else."
NO_FILES = "I can't open files yet, so I only passed on the text."
CHANGED = "(They changed an earlier message.) It now says:\n\n{now}\n\nBefore, it said:\n\n{before}\n\nIf that changes nothing for the work, go on without an answer."
DELETED = "(They deleted an earlier message, so leave it out where you still can.) It said:\n\n{before}"
TO_OPEN = "slack-channel:"  # then a channel id: the conversation of a request that started by itself until its first message opens a thread

log = logging.getLogger("vdept")


def create_app_url() -> str:
    """Slack's page for making the app, filled in with what this adapter needs."""
    manifest = (resources.files("vdept.channels") / "slack-manifest.yaml").read_text()
    return f"https://api.slack.com/apps?new_app=1&manifest_yaml={quote(manifest, safe='')}"


class SlackChannel:
    """One Slack workspace, connected to one manager role."""

    def __init__(
        self,
        backend: Backend,
        project: Project,
        managers: Collection[str],
        target: str,
        web: AsyncWebClient,
        team: str,
        bot: str,
        scopes: Collection[str] = (),
        address: str = "",  # of the workspace, for links
    ):
        self.backend, self.names, self.managers, self.target = backend, Names(project.project), managers, target
        self.project, self.backlog = project, BacklogCommands(backend, project, managers)
        self.web, self.team, self.bot, self.scopes, self.address = web, team, bot, scopes, address
        self._one_at_a_time = asyncio.Lock()  # Slack sends a message again when we are slow, also while we handle it
        self._threads = asyncio.Lock()  # what we keep about a thread is read, changed and saved
        self._shown: dict[str, str] = {}  # request id to its checklist as Slack has it
        self._sessions: dict[str, tuple[str, float]] = {}  # request id to what we told Slack about its session, and when

    # --- from Slack to the department ---

    async def on_request(self, client: SocketModeClient, request: SocketModeRequest) -> None:
        """Slack sends what we do not confirm again, so confirm only once it is saved, or the person was told that it is not."""
        if request.type == "events_api":
            event = request.payload.get("event") or {}
            if event.get("type") == "agent_session_stopped":
                await self.session_stopped(event)
            elif event.get("subtype") in ("message_changed", "message_deleted"):
                await self.changed(event)
            else:
                await self.receive(event)
        await client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        if request.type == "interactive":  # Slack never sends a tap again, and shows an error when we take long
            await self.tapped(request.payload)

    async def receive(self, event: dict) -> None:
        if event.get("type") != "message" or event.get("subtype") not in FROM_PEOPLE or event.get("bot_id") or not event.get("user"):
            return
        channel, thread = event["channel"], event.get("thread_ts") or event["ts"]
        try:
            if request_id := await self._to_stop(event, channel, thread):
                answer = await self._stop(request_id)
            else:
                async with self._one_at_a_time:
                    answer = await self._pass_on(event, channel, thread)
        except Exception:
            log.exception("could not pass on a Slack message")
            answer = "This did not reach the department, so nobody is working on it. Please send it again."
        if answer:
            await self._post(channel, thread, answer)

    async def _to_stop(self, event: dict, channel: str, thread: str) -> str | None:
        """The request that a message stops, if it is that. A stop waits for nothing, such as the files of other messages."""
        if thread == event["ts"] or self._is_foreign(event) or not re.fullmatch(STOP_WORDS, self._typed(event), re.IGNORECASE):
            return None
        return await self.backend.records.latest_request(f"slack:{self.team}:{channel}:{thread}")

    def _is_foreign(self, message: dict) -> bool:
        """Whether it is from someone of another workspace, in a channel that both share."""
        return bool({message.get("team"), message.get("user_team")} - {None, self.team})

    async def _pass_on(self, event: dict, channel: str, thread: str) -> str | None:
        """Save the message and send it. Returns what to tell the person."""
        conversation = f"slack:{self.team}:{channel}:{thread}"
        request_id = await self.backend.records.latest_request(conversation)
        mention, in_thread = f"<@{self.bot}>", event["ts"] != thread
        is_about_goal = in_thread and any(goal.conversation == conversation for goal in await self.backend.records.goals())
        if request_id is None and not is_about_goal and event.get("channel_type") != "im" and mention not in event.get("text", ""):
            return None  # people talking to each other
        if self._is_foreign(event):
            return "I only take requests from people in this workspace."
        text, attached = self._typed(event), event.get("files") or []
        if not text and not attached:
            return "What would you like the department to do?"
        if at_a_glance.is_routines(text):
            return await at_a_glance.routines(self.backend)
        if at_a_glance.is_notes(text):
            return await at_a_glance.notes(self.backend)
        if at_a_glance.is_status(text):
            if request_id and in_thread:
                return await at_a_glance.one_request(self.backend, self.project, request_id)
            return await at_a_glance.department(self.backend, self.project, self._link)
        if request_id and in_thread and re.fullmatch(STOP_WORDS, text, re.IGNORECASE):
            return await self._stop(request_id)
        words = after_the_word(text)
        if words is not None and (parse(words) or request_id is None):
            its_thread = f"{TO_OPEN}{channel}" if in_thread else conversation  # each goal gets a thread of its own
            answer = await self.backlog.answer(parse(words), its_thread, source=f"msg-{channel}-{event['ts']}")
            if in_thread:
                note = "The files are not in it: add the goal in a message of its own." if attached else ""
            else:
                note = await self._keep_files(conversation, attached)
            return answer and f"{answer} {note}".strip()
        if request_id or not is_about_goal:
            await self._react(channel, event["ts"], SEEN)
        note = await self._keep_files(conversation, attached)
        if not text and not await self.backend.records.files(conversation):
            return f"{note} Please write what you need."
        text = _with_names(text, attached, note)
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
            older = [file for message in earlier or [] if not self._is_foreign(message) for file in message.get("files") or []]
            note = f"{note} {await self._keep_files(conversation, older)}".strip()
            zone = await self._time_zone(event["user"])
            request_id = await send_request(self.backend, self.names, self.target, text, "slack", conversation, time_zone=zone)
            await self._follow(request_id, event)
            return note or None
        message_id = f"msg-{channel}-{event['ts']}"
        if event["ts"] == thread or await self.backend.records.get_message(message_id):
            return None  # Slack sent it again
        to, text = await self._addressee(request_id, text)
        await send_reply(self.backend, self.names, self.managers, to, text, message_id)
        await self._follow(request_id, event)
        return note or None

    def _typed(self, message: dict) -> str:
        """What a person wrote to us, without the mention."""
        return plain(message.get("text", "").replace(f"<@{self.bot}>", ""))

    async def changed(self, event: dict) -> None:
        """Someone changed or deleted a message (R75). Slack also says this about our own messages, and when it adds a preview to a link."""
        before, now = event.get("previous_message") or {}, event.get("message") or {}
        if before.get("subtype") not in FROM_PEOPLE or before.get("bot_id") or not before.get("user"):
            return
        is_deleted = event["subtype"] == "message_deleted" or now.get("subtype") == "tombstone"  # that is one with answers under it
        if not is_deleted and before.get("text") == now.get("text"):
            return
        channel, thread = event["channel"], before.get("thread_ts") or before["ts"]
        try:
            async with self._one_at_a_time:
                answer = await self._pass_on_change(event, before, None if is_deleted else now, f"slack:{self.team}:{channel}:{thread}")
        except Exception:
            log.exception("could not pass on a changed message in Slack")
            answer = "Your change did not reach the department. Please write it here as a new message."
        if answer:
            await self._post(channel, thread, answer)

    async def _pass_on_change(self, event: dict, before: dict, now: dict | None, conversation: str) -> str | None:
        """``now`` is None for a message that was deleted."""
        records, channel, was = self.backend.records, event["channel"], self._typed(before)
        request_id = await records.latest_request(conversation)
        if request_id is None:
            mention = f"<@{self.bot}>"
            if now and mention in now.get("text", "") and mention not in before.get("text", ""):  # so now it is for us
                about = {"channel": channel, "channel_type": event.get("channel_type")}
                return await self._pass_on(now | about, channel, before.get("thread_ts") or before["ts"])
            return None
        message = await records.get_message(f"msg-{channel}-{before['ts']}")
        [request] = (await records.overview(request_id)).requests
        has_started_it = message is None and bool(was) and request.text.startswith(was)
        if request.status in ("done", "stopped") or not (message or has_started_it):
            return None  # what is over does not start again because of a typo
        if now is None and has_started_it:
            await self._stop(request_id)
            return f"You deleted the message that started this, so I stopped. {STOPPED.removeprefix('Stopped. ')}"
        if now and re.fullmatch(STOP_WORDS, self._typed(now), re.IGNORECASE):
            return await self._stop(request_id)
        text = CHANGED.format(now=self._typed(now), before=was) if now else DELETED.format(before=was)
        message_id = (
            f"msg-{channel}-{before['ts']}-{'edit' if now else 'delete'}-{((now or {}).get('edited') or {}).get('ts') or event['ts']}"
        )
        if await records.get_message(message_id):
            return None  # Slack sent it again
        agent = await records.get_agent(message.recipient) if message else None
        to = agent.id if agent and agent.status != "done" else request_id
        await send_reply(self.backend, self.names, self.managers, to, text, message_id)
        return None

    async def _time_zone(self, user: str) -> str | None:
        """As set in their Slack profile."""
        try:
            return (await self.web.users_info(user=user))["user"].get("tz")
        except Exception as e:
            log.info("slack: could not look up a time zone: %s", e)
            return None

    async def _link(self, request_id: str) -> str:
        """The address of a request's thread."""
        if not (await self.backend.records.conversation(request_id) or "").startswith(f"slack:{self.team}:"):
            return ""
        channel, ts = await self._place(request_id)
        return f"{self.address}archives/{channel}/p{ts.replace('.', '')}" if self.address and ts else ""

    async def _keep_files(self, conversation: str, attached: list[dict]) -> str:
        """Save what is attached to a message, for the agents (R70). Returns what to tell the person about files that are missing."""
        if not attached:
            return ""
        if CAN_READ_FILES not in self.scopes:
            return NO_FILES
        files, problems = await fetch(self.web, attached)
        await self.backend.records.save_files(conversation, files)
        return f"I could not open {'; '.join(problems)}." if problems else ""

    async def _react(self, channel: str, ts: str, name: str) -> None:
        if CAN_REACT in self.scopes:
            await _try(self.web.reactions_add(channel=channel, timestamp=ts, name=name))

    async def tapped(self, payload: dict) -> None:
        """Someone tapped a button of ours."""
        user, place = payload.get("user") or {}, payload.get("container") or {}
        if payload.get("type") != "block_actions" or user.get("team_id", self.team) != self.team:
            return
        channel, ts = place.get("channel_id"), place.get("message_ts")
        thread = place.get("thread_ts") or ts
        try:
            for action in payload.get("actions") or []:
                if action["action_id"] == slack_checklist.STOP:
                    answer = await self._stop(action["value"], user["id"])
                    await self._post(channel, thread, answer)
                elif action["action_id"].startswith(ANSWER):
                    await self._answered(channel, ts, user["id"], action, payload.get("message") or {})
        except Exception:
            log.exception("could not pass on a tap in Slack")
            await self._post(channel, thread, "That tap did not reach the department. Please write it here instead.")

    async def session_stopped(self, event: dict) -> None:
        """Someone pressed the Stop button that Slack itself shows for an agent."""
        channel, thread = event["channel"], event["thread_ts"]
        try:
            request_id = await self.backend.records.latest_request(f"slack:{self.team}:{channel}:{thread}")
            answer = await self._stop(request_id, event.get("user")) if request_id else ""
        except Exception:
            log.exception("could not pass on a stop in Slack")
            answer = "That did not reach the department, so the work goes on. Please write _stop_ here."
        if answer:
            await self._post(channel, thread, answer)

    async def _answered(self, channel: str, ts: str, user: str, action: dict, question: dict) -> None:
        """The first tap on a question is the answer. It then shows in place of the buttons."""
        tapped, message_id = json.loads(action["value"]), f"msg-{channel}-{ts}-answer"
        async with self._one_at_a_time:
            if await self.backend.records.get_message(message_id):
                return
            text = f'{tapped["option"]}\n\n(They tapped this under your question: "{first_line(tapped["question"], 300)}")'
            agent, _ = await send_reply(self.backend, self.names, self.managers, tapped["agent"], text, message_id)
            await self._follow(agent.request_id, {"user": user})
        kept = [block for block in question.get("blocks") or [] if block["type"] != "actions"]
        chose = {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"<@{user}> chose *{html.escape(tapped['option'], quote=False)}*"}],
        }
        await _try(self.web.chat_update(channel=channel, ts=ts, text=question.get("text") or tapped["option"], blocks=[*kept, chose]))

    async def _stop(self, request_id: str, user: str | None = None) -> str:
        """Stop a request (R68). Returns what to tell the person."""
        records = self.backend.records
        if not await records.stop(request_id, self.managers):
            if (await records.stopped(request_id)).is_stopped:
                return "This is stopped already."
            routine = await self._routine(run_of(request_id))  # under its result, "stop" is about all that would still come
            if routine and await records.remove_routine(routine.name):
                return f"The routine `{routine.name}` is stopped. It ran {when(routine)}. To have it back, write here when it should run."
            return "Nothing is going on here now."
        await self.update(request_id)
        return f"<@{user}> stopped this. {STOPPED.removeprefix('Stopped. ')}" if user else STOPPED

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

    # --- the checklist in the thread (R67) ---

    async def _follow(self, request_id: str, event: dict) -> None:
        """Show the person how the request is doing from now on. What we keep about its thread: who wrote last, the messages that get a
        check mark in the end, the checklist's message, and the steps that were done before."""
        records = self.backend.records
        async with self._threads:
            thread = await records.thread(request_id) or {}
            if not thread.get("is_open"):
                [boss] = [m for m in (await records.overview(request_id)).members if m.agent.manager_id is None]
                before = [step.name for step in boss.agent.steps if step.status == "done"]
                thread = {"person": thread.get("person"), "is_open": True, "is_first": not thread, "before": before, "asked": []}
                self._shown.pop(request_id, None)
            thread["person"] = event.get("user") or thread["person"]
            thread["asked"] += [event["ts"]] if event.get("ts") else []
            await records.save_thread(request_id, thread)
        await self.update(request_id)

    async def run_forever(self) -> None:
        await asyncio.gather(self.deliver_forever(), self.follow_forever(), self.start_routines_forever())

    async def start_routines_forever(self) -> None:
        while True:
            try:
                await start_routines(self.backend, self.names, self.managers)
            except Exception:
                log.exception("slack: could not start the routines; continuing")
            await asyncio.sleep(ROUTINE_SECONDS)

    async def follow_forever(self) -> None:
        while True:
            try:
                for request_id in await self.backend.records.open_threads(f"slack:{self.team}:"):
                    await self.update(request_id)
            except Exception:
                log.exception("slack: could not update the checklists; continuing")
            await asyncio.sleep(FOLLOW_SECONDS)

    async def update(self, request_id: str) -> None:
        """Bring the checklist of a request up to date. A problem with Slack is only logged: the next look tries again."""
        try:
            async with self._threads:
                await self._update(request_id)
        except SlackApiError as e:
            log.warning("slack: could not update the checklist of %s: %s", request_id, e.response["error"])
            if e.response["error"] in GONE | {"message_not_found"}:
                await self.backend.records.save_thread(request_id, {"is_open": False})
        except Exception as e:
            log.warning("slack: could not update the checklist of %s: %s", request_id, e)

    async def _update(self, request_id: str) -> None:
        records = self.backend.records
        channel, thread_ts = await self._place(request_id)
        thread = await records.thread(request_id)
        if thread is None:  # a goal that has started: the message that added it opened the thread
            thread = {"person": None, "is_open": True, "is_first": True, "before": [], "asked": [thread_ts]}
        if not thread["is_open"] or not thread_ts:
            return
        asks = bool(open_questions(await records.messages([request_id])))
        now = slack_checklist.of(await records.overview(request_id), self.names.project, thread["before"], asks)
        blocks, is_over = now.blocks(request_id, can_tap=CAN_REACT in self.scopes), now.state == "done"
        if "ts" not in thread:
            if not is_over or thread["is_first"]:
                posted = await self.web.chat_postMessage(channel=channel, thread_ts=thread_ts, text=now.text(), blocks=blocks)
                thread["ts"] = posted["ts"]
        elif is_over and not now.steps and not thread["is_first"]:  # it was only a question, and its answer says enough
            await _try(self.web.chat_delete(channel=channel, ts=thread["ts"]))
        elif self._shown.get(request_id) != json.dumps(blocks):
            await self.web.chat_update(channel=channel, ts=thread["ts"], text=now.text(), blocks=blocks)
        self._shown[request_id] = json.dumps(blocks)
        await self._tell_session(request_id, SESSION_STATES.get(now.state, "active"), channel, thread_ts, thread["person"])
        if is_over:
            for ts in thread["asked"] if CAN_REACT in self.scopes else []:
                await _try(self.web.reactions_remove(channel=channel, timestamp=ts, name=SEEN))
                await self._react(channel, ts, FINISHED)
            del self._shown[request_id]
            self._sessions.pop(request_id, None)
            thread = {"person": thread["person"], "is_open": False}
        await records.save_thread(request_id, thread)

    async def _tell_session(self, request_id: str, state: str, channel: str, thread_ts: str, person: str | None) -> None:
        """Agent mode: Slack shows by itself that VD is working, with a Stop button, and lists the thread among the person's sessions."""
        told, at = self._sessions.get(request_id, ("", 0.0))
        if IS_AGENT not in self.scopes or (told == state and (state != "processing" or time.monotonic() - at < RENEW_SECONDS)):
            return
        self._sessions[request_id] = state, time.monotonic()  # also when it fails: the thread itself says the same
        session = {"channel_id": channel, "thread_ts": thread_ts, "status": state}
        if not told:  # both count only for a new session
            [request] = (await self.backend.records.overview(request_id)).requests
            session |= {"title": first_line(request.text, 200)} | ({"initiator_user_id": person} if person else {})
        await _try(self.web.api_call("agents.sessions.setStatus", json=session))

    async def _place(self, request_id: str) -> tuple[str, str]:
        """The channel of a request, and its thread there: empty while no message has opened one."""
        conversation = await self.backend.records.conversation(request_id) or ""
        channel, _, thread = conversation.removeprefix(TO_OPEN).removeprefix(f"slack:{self.team}:").partition(":")
        return channel, thread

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
        channel, thread = await self._place(env.request_id)
        manager = await self.backend.records.first_manager(env.request_id)
        try:
            buttons = _buttons(env) if CAN_REACT in self.scopes else []  # an app that is too old to react cannot be tapped either
            if text := render(env, is_manager=env.reply_to == manager.id, has_buttons=bool(buttons)):
                routine = None if thread else run_of(env.request_id)
                if routine:
                    text += f"\n\n_{await self._about(routine)}_"
                elif not thread:
                    thread = await self._open_thread(channel, env.request_id)
                ts = await self._post(channel, thread, text, await self._person(env) if needs_person(env) else None, buttons)
                if routine:
                    thread = await self._start_thread(channel, env.request_id, ts)
                if env.payload.get("files"):
                    await self._share_files(channel, thread, env)
            await self.update(env.request_id)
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
        schedule = re.fullmatch(r"req-(.+)-\d{4}-\d\d-\d\d", request_id)
        what = schedule[1].replace("-", " ").capitalize() if schedule else first_line(request.text, 100)
        text = f"**{what}**\nThis started by itself in {self.names.project}. Write in this thread to add something or to answer."
        return await self._start_thread(channel, request_id, (await self.web.chat_postMessage(channel=channel, markdown_text=text))["ts"])

    async def _start_thread(self, channel: str, request_id: str, thread: str) -> str:
        await self.backend.records.save_thread(request_id, {"is_open": False})  # nobody waits for it, so it has no checklist
        await self.backend.records.set_conversation(request_id, f"slack:{self.team}:{channel}:{thread}")
        return thread

    async def _routine(self, name: str | None) -> Routine | None:
        return next((routine for routine in await self.backend.records.routines() if routine.name == name), None)

    async def _about(self, routine: str) -> str:
        """The last line of what a routine tells: its result is the first message of its thread (R72)."""
        found = await self._routine(routine)
        return f"This comes {when(found)}. Write here to change or stop it." if found else "You asked for this earlier."

    async def _share_files(self, channel: str, thread: str, env: Envelope) -> None:
        """Put an agent's files under its message (R71). The message is there already, so what goes wrong is told and not tried again."""
        names = ", ".join(env.payload["files"])
        if CAN_SEND_FILES not in self.scopes:
            problem = "this Slack app may not send files yet. The README says how, under 'Update the Slack app'"
        else:
            try:
                return await share(self.web, channel, thread, await self.backend.records.message_files(env.message_id))
            except Exception as e:
                log.warning("slack: could not send %s: %s", names, e)
                problem = e.response["error"].replace("_", " ") if isinstance(e, SlackApiError) else type(e).__name__
        await _try(self._post(channel, thread, f"I could not attach {names}: {problem}."))

    async def _later(self, delivery: Delivery, error: Exception, at_least: int = 0) -> None:
        delay = max(at_least, min(5 * 2 ** min(delivery.num_delivered - 1, 10), MAX_RETRY_SECONDS))
        log.warning("slack: could not post a message; trying again in %s s: %s", delay, error)
        await delivery.nak(delay)

    async def _person(self, env: Envelope) -> str | None:
        """Who to tag: whoever wrote last in this thread or, when nobody did, whoever wrote to VD last."""
        thread = await self.backend.records.thread(env.request_id) or {}
        return thread.get("person") or await self.backend.records.last_writer(f"slack:{self.team}:")

    async def _post(self, channel: str, thread: str, text: str, person: str | None = None, buttons: Collection[dict] = ()) -> str:
        """Without a thread, the message starts one. Returns the time of the thread."""
        parts = split(text)
        for number, part in enumerate(parts, 1):
            content: dict = {"markdown_text": part}
            tag = f"<@{person}>" if person and number == 1 else ""
            if tag or (buttons and number == len(parts)):  # a tag and buttons are blocks, and those do not go with markdown_text
                blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": tag}}] if tag else []
                blocks.append({"type": "markdown", "text": part})
                blocks += [{"type": "actions", "elements": buttons}] if buttons and number == len(parts) else []
                content = {"text": f"{tag} {part}".strip()[:MOST_FALLBACK], "blocks": blocks}
            posted = await self.web.chat_postMessage(channel=channel, thread_ts=thread or None, unfurl_links=False, **content)
            thread = thread or posted["ts"]
        return thread


async def _try(call: Awaitable) -> None:
    """For what nobody misses, such as a reaction that is there already."""
    try:
        await call
    except Exception as e:
        log.info("slack: %s", e)


def _with_names(text: str, attached: list[dict], note: str) -> str:
    """The message with the names of its files, so that it says which ones it is about."""
    names = ", ".join(file.get("name") or file["id"] for file in attached)
    if not names:
        return text
    return f"{text or 'See the attached file.'}\n\n(Attached: {names}.{' Not all of it could be opened.' if note else ''})"


def needs_person(env: Envelope) -> bool:
    """Whether this message waits for the person. VD's own notice about pull requests to merge asks no question."""
    return env.type == "task.blocked" or bool(env.payload.get("expects_reply")) or (env.message_id or "").startswith("msg-rest-")


def _buttons(env: Envelope) -> list[dict]:
    options, question = env.payload.get("options") or [], env.payload.get("text", "")
    return [
        {
            "type": "button",
            "action_id": f"{ANSWER}-{number}",
            "text": {"type": "plain_text", "text": option},
            "value": json.dumps({"agent": env.reply_to, "option": option, "question": first_line(question, 300)}, ensure_ascii=False),
        }
        for number, option in enumerate(options)
    ]


def _as_context(earlier: list[dict] | None) -> str:
    if earlier is None:
        return "\n\n(This was written in a Slack thread whose earlier messages could not be read.)"
    said = [f"- {message.get('user', 'an app')}: {plain(message.get('text', ''))}" for message in earlier]
    return "\n\nEarlier in this Slack thread, for context only:\n" + "\n".join(said) if said else ""


def plain(text: str) -> str:
    """What the person typed: Slack wraps links in <...|...> and escapes &, < and >."""
    return html.unescape(re.sub(r"<((?:https?|mailto):[^|>]+)(?:\|[^>]*)?>", r"\1", text)).strip()


def render(env: Envelope, is_manager: bool, has_buttons: bool = False) -> str:
    """A message for the person, in Markdown. The manager is who they talk to, so only other agents are named."""
    is_only_files = env.payload.get("files") and not env.payload.get("expects_reply")  # who made them does not matter
    who = "" if is_manager or is_only_files else f"`{env.reply_to}` ({env.from_}): "
    if env.type != "human.question":  # empty when the manager has said it all in a message before
        return f"{who}{env.payload.get('summary', '')}" if env.payload.get("summary") else ""
    text = who + env.payload.get("text", "")
    if not has_buttons:
        text += "".join(f"\n- {option}" for option in env.payload.get("options") or [])
    if env.payload.get("expects_reply") and not is_manager and not has_buttons:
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
    scopes = me.headers.get("x-oauth-scopes", "").replace(" ", "").split(",")
    if missing := {CAN_REACT, CAN_READ_FILES, CAN_SEND_FILES, IS_AGENT} - set(scopes):
        log.warning("slack: this app cannot do everything yet, because it lacks %s. See 'Update the Slack app' in the README", missing)
    channel = SlackChannel(backend, project, managers, target, web, me["team_id"], me["user_id"], scopes, me.get("url", ""))
    client = SocketModeClient(app_token=app_token, web_client=web)
    try:
        client.wss_uri = await client.issue_new_wss_url()  # connect() would try a refused token forever
        client.socket_mode_request_listeners.append(channel.on_request)
        await client.connect()
    except BaseException:
        await client.close()
        raise
    return channel, client

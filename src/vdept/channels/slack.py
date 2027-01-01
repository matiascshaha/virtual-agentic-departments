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
from ..department.config import Project, model_name
from ..messages.envelope import Envelope
from ..messages.naming import Names
from ..records.base import FollowedPull, Request
from ..records.describe import asked_for, first_line
from ..runtime.backlog import unanswered
from ..runtime.followed_pulls import CannotFollow, address, name_of
from ..runtime.sending import OUTAGE
from . import at_a_glance, slack_checklist, slack_threads
from .backlog import BacklogCommands, after_the_word, parse
from .slack_commands import (
    FORK,
    LISTEN,
    QUIET,
    RESTART,
    STOP_WORDS,
    Pick,
    PullAsked,
    is_about_models,
    picked_model,
    plain,
    pull_to_follow,
    pull_to_unfollow,
)
from .slack_files import fetch, share
from .slack_listening import ROUTE, Listener
from .terminal import send_reply, send_request

BOT_TOKEN, APP_TOKEN = "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"
CONSUMER = "channel-slack"  # its place in the human outbox, so a restart loses nothing
MOST_FALLBACK = 3_000  # characters of a message with blocks, for its notification
MAX_TEXT = 12_000  # characters in one Slack message with Markdown
MOST_IN_A_THREAD = 1000  # messages that Slack gives in one answer
MAX_RETRY_SECONDS = 300
FROM_PEOPLE = {None, "file_share", "thread_broadcast"}  # other kinds are edits, joins and the like
GONE = {"channel_not_found", "is_archived", "not_in_channel", "cannot_reply_to_message"}  # trying again does not help
FOLLOW_SECONDS = 5  # between looks at the requests whose checklist is open
SEEN, FINISHED = "eyes", "white_check_mark"  # reactions on the person's message
CAN_REACT, CAN_READ_FILES, CAN_SEND_FILES = "reactions:write", "files:read", "files:write"  # permissions that came later than the rest
IS_AGENT = "assistant:write"  # the app is declared as an agent, so Slack shows its threads as sessions with a state
SESSION_STATES = {"working": "processing", "blocked": "suspended"}  # by the checklist's. Any other is "active": nothing is going on
RENEW_SECONDS = 30 * 60  # Slack takes a session that says "processing" for an hour as over
ANSWER = "answer"  # how the ids of the buttons under a question begin
STOPPED = "Stopped. What was built so far is kept. Write here when you want it to go on, or do something else."
NOT_ALLOWED = "I only take requests from the people on my list. Whoever runs me can add you to it."
NO_FILES = "I can't open files yet, so I only passed on the text."
CHANGED = "(They changed an earlier message.) It now says:\n\n{now}\n\nBefore, it said:\n\n{before}\n\nIf that changes nothing for the work, go on without an answer. What you asked them before is still open."
DELETED = "(They deleted an earlier message, so leave it out where you still can.) It said:\n\n{before}"
GOAL_STAYS = "Goal {number} is still on the list as it was. To change it, write `backlog change {number} <goal>`, and to take it off, `backlog remove {number}`."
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
        self.mention = f"<@{bot}>"
        self.people = next((channel.people for channel in project.channels if channel.adapter == "slack"), None)
        self.listener = Listener(self)
        self.one_at_a_time = asyncio.Lock()  # Slack sends a message again when we are slow, also while we handle it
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
            elif event.get("type") == "member_joined_channel":
                await slack_threads.say_hello(self, event)
            else:
                await self.receive(event)
        await client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        if request.type == "interactive":  # Slack never sends a tap again, and shows an error when we take long
            await self.tapped(request.payload)

    async def receive(self, event: dict) -> None:
        if event.get("type") != "message" or not self.is_from_person(event):
            return
        channel, thread = event["channel"], event.get("thread_ts") or event["ts"]
        if not self.may_use(event["user"]) and not self.is_foreign(event):
            is_ours = event["ts"] != thread and await self.backend.records.latest_request(f"slack:{self.team}:{channel}:{thread}")
            is_for_us = is_ours or event.get("channel_type") == "im" or self.mention in event.get("text", "")
            return await self.refuse(channel, event.get("thread_ts"), event["user"]) if is_for_us else None
        try:
            if request_id := await self._to_stop(event, channel, thread):
                answer = await self._stop_all(request_id, f"slack:{self.team}:{channel}:{thread}")
            else:
                async with self.one_at_a_time:
                    answer = await self.pass_on(event, channel, thread)
        except Exception:
            log.exception("could not pass on a Slack message")
            answer = "This did not reach the department, so nobody is working on it. Please send it again."
        if answer:
            await self.post(channel, thread, answer)

    async def _to_stop(self, event: dict, channel: str, thread: str) -> str | None:
        """The request that a message stops, if it is that. A stop waits for nothing, such as the files of other messages."""
        if thread == event["ts"] or self.is_foreign(event) or not re.fullmatch(STOP_WORDS, self.typed(event), re.IGNORECASE):
            return None
        return await self.backend.records.latest_request(f"slack:{self.team}:{channel}:{thread}")

    def is_from_person(self, message: dict) -> bool:
        return message.get("subtype") in FROM_PEOPLE and not message.get("bot_id") and bool(message.get("user"))

    def may_use(self, user: str | None) -> bool:
        """Whether this person may give VD work (R80)."""
        return self.people is None or user in self.people

    async def refuse(self, channel: str, thread: str | None, user: str) -> None:
        """Tell someone who may not use VD. Nobody else sees it. Slack shows it in a thread only when that has an answer already."""
        await _try(self.web.chat_postEphemeral(channel=channel, user=user, thread_ts=thread, text=NOT_ALLOWED))

    async def is_shared(self, channel: str) -> bool:
        """Whether people of another company are in it."""
        info = (await self.web.conversations_info(channel=channel))["channel"]
        return bool(info.get("is_ext_shared") or info.get("is_pending_ext_shared"))

    async def is_private(self, channel: str) -> bool:
        info = (await self.web.conversations_info(channel=channel))["channel"]
        return bool(info.get("is_private") or info.get("is_im") or info.get("is_mpim"))

    def is_foreign(self, message: dict) -> bool:
        """Whether it is from someone of another workspace, in a channel that both share."""
        return bool({message.get("team"), message.get("user_team")} - {None, self.team})

    def is_outsider(self, message: dict) -> bool:
        """Whether a person wrote it who may not give VD work, in any kind of message, such as one with `/me`."""
        user = None if message.get("bot_id") else message.get("user")
        return self.is_foreign(message) or (user not in (None, self.bot) and not self.may_use(user))

    async def pass_on(
        self, event: dict, channel: str, thread: str, is_for_us: bool = False, others: Collection[str] = (), note: str = ""
    ) -> str | None:
        """Save the message and send it. Returns what to tell the person. ``is_for_us``: it was judged to be for VD, though nobody is tagged.
        ``others`` are more messages that are in it, and ``note`` is for the agent that gets it."""
        conversation = f"slack:{self.team}:{channel}:{thread}"
        request_id = await self.backend.records.latest_request(conversation)
        mention, in_thread = self.mention, event["ts"] != thread
        if in_thread and not self.is_foreign(event) and (answer := await self._unfollow(conversation, self.typed(event))):
            return answer
        is_about_goal = in_thread and any(goal.conversation == conversation for goal in await self.backend.records.goals())
        is_for_us = is_for_us or event.get("channel_type") == "im" or mention in event.get("text", "")
        if request_id is None and not is_about_goal and not is_for_us:
            await self.listener.hear(channel, thread if in_thread else "")
            return None  # people talking to each other, as long as nobody asked VD to listen
        if self.is_foreign(event):
            return "I only take requests from people in this workspace."
        text, attached = self.typed(event), event.get("files") or []
        write_here = "Write here" if event.get("channel_type") == "im" else "Tag me here and write"  # nothing else is for us yet
        if not text and not attached:
            return f"What would you like the department to do? {write_here} what you need."
        if at_a_glance.is_status(text):
            if request_id and in_thread:
                return await at_a_glance.one_request(self.backend, self.project, request_id)
            return await at_a_glance.department(self.backend, self.project, self._link)
        if request_id and in_thread and re.fullmatch(STOP_WORDS, text, re.IGNORECASE):
            return await self.stop(request_id)
        if LISTEN.fullmatch(text) or QUIET.fullmatch(text):
            return await self.listener.turn(event, is_on=bool(LISTEN.fullmatch(text)))
        if RESTART.fullmatch(text):
            return await slack_threads.restart(self, event, thread, request_id)
        if FORK.fullmatch(text):
            return await slack_threads.fork(self, event, thread, request_id)
        if asked := pull_to_follow(text):
            return await self._follow_pull(conversation, asked, event["user"])
        if re.match("unfollow", text, re.IGNORECASE) and pull_to_unfollow(text)[0]:
            return "I am not following that here. Write _unfollow_ in the thread where I am."
        words = after_the_word(text)
        if words is not None and (parse(words) or request_id is None):
            its_thread = f"{TO_OPEN}{channel}" if in_thread else conversation  # each goal gets a thread of its own
            answer = await self.backlog.answer(parse(words), its_thread, source=f"msg-{channel}-{event['ts']}")
            if in_thread:
                note = "The files are not in it: add the goal in a message of its own." if attached else ""
            else:
                note = await self._keep_files(conversation, attached)
            return answer and f"{answer} {note}".strip()
        pick = None if is_about_goal and request_id is None else picked_model(text)  # a goal has no model before it has a request
        if pick and request_id and await self._was_asked_about_models(request_id):
            pick = None  # it is the answer
        if pick and not pick.rest and not attached:
            return await self._pick(request_id, pick, write_here)
        text = pick.rest if pick else text
        if request_id or not is_about_goal:
            await self.react(channel, event["ts"], SEEN)
        problem = await self._keep_files(conversation, attached)
        if not text and not await self.backend.records.files(conversation):
            return f"{problem} {write_here} what you need.".strip()
        text = _with_names(text, attached, problem)
        if is_about_goal and request_id is None:
            if goal := await self.backend.records.add_to_goal(conversation, text, f"msg-{channel}-{event['ts']}"):
                return f"Added to goal {goal.number}. {problem}".strip()
            request_id = await self.backend.records.latest_request(conversation)  # it has just started
        if request_id is None:
            listens = not in_thread and event.get("channel_type") != "im" and await self.listener.is_on(channel)
            earlier = await self.earlier(channel, thread, event["ts"]) if in_thread else []
            opening = earlier[0].get("text", "") if earlier else ""
            was_for_us = event.get("channel_type") == "im" or mention in opening
            if was_for_us and after_the_word(plain(opening.replace(mention, ""))) is not None:
                return f"This thread is about the backlog, so nothing started. {self.backlog.help()}"
            text += f"{slack_threads.EARLIER}{slack_threads.told(self, earlier)}" if earlier != [] else ""
            if listens:
                before = [message for message in await self.listener.before(channel, event["ts"]) if message["ts"] not in others]
                text += (
                    f"{slack_threads.EARLIER.replace('thread', 'channel')}{slack_threads.told(self, before, slack_threads.LONGEST)}"
                    if before
                    else ""
                )
            pick = pick or self._picked_before(earlier)
            older = [file for message in earlier or [] if not self.is_outsider(message) for file in message.get("files") or []]
            problem = f"{problem} {await self._keep_files(conversation, older)}".strip()
            model = pick and pick.model
            request_id = await send_request(self.backend, self.names, self.target, text, "slack", conversation, model=model)
            await self.follow(request_id, event, others=others)
            await self.listener.has_own_thread(conversation)
            return _joined(pick and pick.problem, problem)
        message_id = f"msg-{channel}-{event['ts']}"
        if (known := await self.backend.records.get_message(message_id)) and known.request_id != request_id:
            message_id += f"-in-{request_id}"  # it went to another thread first
            known = await self.backend.records.get_message(message_id)
        if event["ts"] == thread or known:
            return None  # Slack sent it again
        if pick and not pick.problem:
            await self.backend.records.set_model(request_id, pick.model)
        to, text = await self._addressee(request_id, text)
        await send_reply(self.backend, self.names, self.managers, to, text + note, message_id)
        await self.follow(request_id, event)
        return _joined(pick and pick.problem, problem)

    async def _pick(self, request_id: str | None, pick: Pick, write_here: str) -> str:
        """A message that only says which model to use (R74)."""
        if pick.problem:
            return pick.problem
        name = model_name(pick.model) if pick.model else "its usual model"
        if request_id is None:
            return f"{write_here} what you need, and I'll use {name} for it." if pick.model else f"{write_here} what you need."
        await self.backend.records.set_model(request_id, pick.model)
        return f"From the next step on, this thread uses {name}."

    async def _was_asked_about_models(self, request_id: str) -> bool:
        records = self.backend.records
        questions = unanswered((await records.overview(request_id)).members, await records.messages([request_id]))
        return any(is_about_models(question) for question in questions.values())

    def _picked_before(self, earlier: list[dict] | None) -> Pick | None:
        """The model that someone asked for in a message of its own, before there was a request."""
        said = [message for message in earlier or [] if self.is_from_person(message) and not self.is_outsider(message)]
        picks = [picked_model(self.typed(message)) for message in said]
        return next((pick for pick in reversed(picks) if pick and not pick.rest and not pick.problem), None)

    async def _follow_pull(self, conversation: str, asked: PullAsked, person: str) -> str:
        """Start telling a thread about a pull request (R75). The managers' machines look at it, because this one may not see GitHub."""
        try:
            url = address(self.project, asked.repo, asked.number)
        except CannotFollow as e:
            return str(e)
        link = f"[{name_of(url)}]({url})"
        if not await self.backend.records.follow_pull(FollowedPull(conversation, url, person)):
            return f"I am following {link} already."
        return (
            f"I am following {link}. I'll write here when its checks finish, when someone reviews it, and when it is merged. To end that, "
            "write _unfollow_."
        )

    async def _unfollow(self, conversation: str, text: str) -> str:
        """Returns nothing when that is not what the text asks."""
        is_asked, pull = pull_to_unfollow(text)
        if not is_asked and not re.fullmatch(STOP_WORDS, text, re.IGNORECASE):
            return ""
        followed = [one.url for one in await self.backend.records.followed_pulls(conversation)]
        if pull:
            try:
                place = address(self.project, pull.repo, pull.number) if pull.repo else f"/pull/{pull.number}"
            except CannotFollow:
                return ""
            followed = [url for url in followed if url.lower().endswith(place.lower())]
        for url in followed:
            await self.backend.records.unfollow_pull(conversation, url)
        return f"I stopped following {', '.join(f'[{name_of(url)}]({url})' for url in followed)}." if followed else ""

    async def _stop_all(self, request_id: str, conversation: str) -> str:
        """What "stop" ends in a thread: its request, and the news about pull requests."""
        unfollowed, is_over = await self._unfollow(conversation, "stop"), (await self._request(request_id)).status == "done"
        return unfollowed if unfollowed and is_over else _joined(await self.stop(request_id), unfollowed)

    async def _request(self, request_id: str) -> Request:
        [request] = (await self.backend.records.overview(request_id)).requests
        return request

    def typed(self, message: dict) -> str:
        """What a person wrote to us, without the mention."""
        return plain(message.get("text", "").replace(self.mention, ""))

    async def changed(self, event: dict) -> None:
        """Someone changed or deleted a message (R73). Slack also says this about our own messages, and when it adds a preview to a link."""
        before, now = event.get("previous_message") or {}, event.get("message") or {}
        if not self.is_from_person(before) or self.is_outsider(before):
            return
        is_deleted = event["subtype"] == "message_deleted" or now.get("subtype") == "tombstone"  # that is one with answers under it
        if not is_deleted and before.get("text") == now.get("text"):
            return
        channel, thread = event["channel"], before.get("thread_ts") or before["ts"]
        try:
            async with self.one_at_a_time:
                answer = await self._pass_on_change(event, before, None if is_deleted else now, f"slack:{self.team}:{channel}:{thread}")
        except Exception:
            log.exception("could not pass on a changed message in Slack")
            answer = "Your change did not reach the department. Please write it here as a new message."
        if answer:
            await self.post(channel, thread, answer)

    async def _pass_on_change(self, event: dict, before: dict, now: dict | None, conversation: str) -> str | None:
        """``now`` is None for a message that was deleted."""
        records, channel, was = self.backend.records, event["channel"], self.typed(before)
        source = f"msg-{channel}-{before['ts']}"
        if (goal := await records.goal_from(source)) and goal.request_id is None:
            return GOAL_STAYS.format(number=goal.number)
        message, own = await records.get_message(source), goal.request_id if goal else await records.latest_request(conversation)
        elsewhere = message and await self.latest(message.request_id)
        listening = await self.listener.state(conversation) if before.get("thread_ts") in (None, before["ts"]) else None
        passed_to = None if own else (listening or {}).get("passed_to")  # where a message of the channel is now. It can have been moved
        request_id = own or passed_to or elsewhere
        if request_id is None:
            mention = self.mention
            if now and mention in now.get("text", "") and mention not in before.get("text", ""):  # so now it is for us
                about = {"channel": channel, "channel_type": event.get("channel_type")}
                return await self.pass_on(now | about, channel, before.get("thread_ts") or before["ts"])
            return None
        if elsewhere != request_id:
            there, message = message, await records.get_message(f"{source}-in-{request_id}")
        asked = (await records.thread(request_id) or {}).get("asked", [])
        has_started_it = goal.source == source if goal else bool(own) and message is None and before["ts"] in asked
        if own and message is None and elsewhere and not has_started_it:  # an answer that went there before this thread had its own work
            request_id, message = elsewhere, there
        request = await self._request(request_id)
        if request.status in ("done", "stopped") or not (message or has_started_it or goal or passed_to):
            return None  # what is over does not start again because of a typo
        if now is None and has_started_it:
            await self.stop(request_id)
            return f"You deleted the message that started this, so I stopped. {STOPPED.removeprefix('Stopped. ')}"
        if now and re.fullmatch(STOP_WORDS, self.typed(now), re.IGNORECASE):
            if passed_to:  # by a guess, so a person taps
                return await self.listener.offer_to_stop(channel, before["ts"], [request_id])
            return await self.stop(request_id)
        text = CHANGED.format(now=self.typed(now), before=was) if now else DELETED.format(before=was)
        message_id = f"{source}-{'edit' if now else 'delete'}-{((now or {}).get('edited') or {}).get('ts') or event['ts']}"
        if await records.get_message(message_id):
            return None  # Slack sent it again
        boss = await records.first_manager(request_id)
        for agent_id in [await self._now(message.recipient), boss.id] if message else [boss.id]:
            if not (await records.latest_task(agent_id)).is_finished:  # or it would start a new run over a typo
                await send_reply(self.backend, self.names, self.managers, agent_id, text, message_id, can_answer=False)
                break
        return None

    async def _now(self, agent_id: str) -> str:
        """The agent, or the manager that took its place after a `!restart`: writing to the old one would start it again."""
        request_id = (await self.backend.records.get_agent(agent_id)).request_id
        latest = await self.latest(request_id)
        return agent_id if latest == request_id else (await self.backend.records.first_manager(latest)).id

    async def latest(self, request_id: str) -> str:
        """The request that goes on in the thread of this one."""
        records = self.backend.records
        return await records.latest_request(await records.conversation(request_id) or "") or request_id

    async def _link(self, request_id: str) -> str:
        """The address of a request's thread."""
        if not (await self.backend.records.conversation(request_id) or "").startswith(f"slack:{self.team}:"):
            return ""
        channel, ts = await self.place(request_id)
        return self.link_to(channel, ts) if self.address and ts else ""

    def link_to(self, channel: str, ts: str) -> str:
        return f"{self.address}archives/{channel}/p{ts.replace('.', '')}"

    async def _keep_files(self, conversation: str, attached: list[dict]) -> str:
        """Save what is attached to a message, for the agents (R70). Returns what to tell the person about files that are missing."""
        if not attached:
            return ""
        if CAN_READ_FILES not in self.scopes:
            return NO_FILES
        files, problems = await fetch(self.web, attached)
        await self.backend.records.save_files(conversation, files)
        return f"I could not open {'; '.join(problems)}." if problems else ""

    async def react(self, channel: str, ts: str, name: str) -> None:
        if CAN_REACT in self.scopes:
            await _try(self.web.reactions_add(channel=channel, timestamp=ts, name=name))

    async def tapped(self, payload: dict) -> None:
        """Someone tapped a button of ours."""
        user, place = payload.get("user") or {}, payload.get("container") or {}
        if payload.get("type") != "block_actions" or user.get("team_id", self.team) != self.team:
            return
        channel, ts = place.get("channel_id"), place.get("message_ts")
        thread = place.get("thread_ts") or ts
        if not self.may_use(user["id"]):
            return await self.refuse(channel, place.get("thread_ts"), user["id"])
        try:
            for action in payload.get("actions") or []:
                if action["action_id"].startswith(ROUTE):
                    await self._routed(channel, ts, thread, user["id"], action, payload.get("message") or {})
                elif action["action_id"].startswith(slack_checklist.STOP):
                    answer = await self.stop(action["value"], user["id"])
                    await self.post(channel, thread, answer)
                elif action["action_id"].startswith(ANSWER):
                    await self._answered(channel, ts, user["id"], action, payload.get("message") or {})
        except Exception:
            log.exception("could not pass on a tap in Slack")
            await self.post(channel, thread, "That tap did not reach the department. Please write it here instead.")

    async def session_stopped(self, event: dict) -> None:
        """Someone pressed the Stop button that Slack itself shows for an agent."""
        channel, thread = event["channel"], event["thread_ts"]
        if event.get("user") and not self.may_use(event["user"]):
            return await self.refuse(channel, thread, event["user"])
        try:
            request_id = await self.backend.records.latest_request(f"slack:{self.team}:{channel}:{thread}")
            answer = await self.stop(request_id, event.get("user")) if request_id else ""
        except Exception:
            log.exception("could not pass on a stop in Slack")
            answer = "That did not reach the department, so the work goes on. Please write _stop_ here."
        if answer:
            await self.post(channel, thread, answer)

    async def _answered(self, channel: str, ts: str, user: str, action: dict, question: dict) -> None:
        """The first tap on a question is the answer. It then shows in place of the buttons."""
        tapped, message_id = json.loads(action["value"]), f"msg-{channel}-{ts}-answer"
        async with self.one_at_a_time:
            if await self.backend.records.get_message(message_id):
                return
            text = f'{tapped["option"]}\n\n(They tapped this under your question: "{first_line(tapped["question"], 300)}")'
            to = await self._now(tapped["agent"])
            agent, _ = await send_reply(self.backend, self.names, self.managers, to, text, message_id)
            await self.follow(agent.request_id, {"user": user})
        await self._show_choice(channel, ts, user, tapped["option"], question)

    async def _show_choice(self, channel: str, ts: str, user: str, option: str, question: dict) -> None:
        """What someone tapped, in place of the buttons."""
        text = f"<@{user}> chose *{html.escape(option, quote=False)}*"
        chose = {"type": "context", "elements": [{"type": "mrkdwn", "text": text}]}
        blocks = [chose if block["type"] == "actions" else block for block in question["blocks"]]
        await _try(self.web.chat_update(channel=channel, ts=ts, text=question.get("text") or option, blocks=blocks))

    async def _routed(self, channel: str, ts: str, thread: str, user: str, action: dict, question: dict) -> None:
        """Someone said where a message of the channel belongs (R79)."""
        async with self.one_at_a_time:
            is_new = await self.listener.routed(channel, thread, action["value"])
        if not is_new:
            note = "That is settled already. You can write here where it belongs, and tag me."
            await _try(self.web.chat_postEphemeral(channel=channel, user=user, thread_ts=thread, text=note))
        else:
            await self._show_choice(channel, ts, user, (action.get("text") or {}).get("text", "this"), question)

    async def stop(self, request_id: str, user: str | None = None) -> str:
        """Stop a request (R68). Returns what to tell the person."""
        records = self.backend.records
        if not await records.stop(request_id, self.managers):
            return "This is stopped already." if (await records.stopped(request_id)).is_stopped else "Nothing is going on here now."
        await self.update(request_id)
        return f"<@{user}> stopped this. {STOPPED.removeprefix('Stopped. ')}" if user else STOPPED

    async def earlier(self, channel: str, thread: str, ts: str) -> list[dict] | None:
        """What was said in a thread before a message in it: its first message and the last ones. None if Slack refuses."""
        try:
            answer = await self.web.conversations_replies(channel=channel, ts=thread, latest=ts, limit=MOST_IN_A_THREAD)
        except SlackApiError as e:
            log.warning("slack: could not read the earlier messages of a thread: %s", e)
            return None
        said = [message for message in answer["messages"] if message["ts"] != ts]
        return [*said[:1], *said[1:][1 - slack_threads.MAX_EARLIER :]]

    async def _addressee(self, request_id: str, text: str) -> tuple[str, str]:
        """The request's manager, or the agent of this request whose id the message starts with."""
        if match := re.match(r"`?([\w-]+)`?:\s*(.+)", text, re.DOTALL):
            agent = await self.backend.records.get_agent(match[1])
            if agent and agent.request_id == request_id:
                return agent.id, match[2]
        return request_id, text

    # --- the checklist in the thread (R67) ---

    async def follow(self, request_id: str, event: dict, others: Collection[str] = ()) -> None:
        """Show the person how the request is doing from now on. What we keep about its thread: who wrote last, the messages that get a
        check mark in the end, the checklist's message, and the steps that were done before. ``others`` are more messages that get a mark."""
        records = self.backend.records
        async with self._threads:
            thread = await records.thread(request_id) or {}
            if not thread.get("is_open"):
                [boss] = [m for m in (await records.overview(request_id)).members if m.agent.manager_id is None]
                before = [step.name for step in boss.agent.steps if step.status == "done"]
                thread = {"person": thread.get("person"), "is_open": True, "is_first": not thread, "before": before, "asked": []}
                self._shown.pop(request_id, None)
            thread["person"] = event.get("user") or thread["person"]
            asked = [*others, *([event["ts"]] if event.get("ts") else [])]
            thread["asked"] += [ts for ts in asked if ts not in thread["asked"]]
            await records.save_thread(request_id, thread)
        await self.update(request_id)

    async def run_forever(self) -> None:
        await asyncio.gather(self.deliver_forever(), self.follow_forever(), self.listener.run_forever())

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
        channel, thread_ts = await self.place(request_id)
        thread = await records.thread(request_id)
        if thread is None:  # a goal that has started: the message that added it opened the thread
            thread = {"person": None, "is_open": True, "is_first": True, "before": [], "asked": [thread_ts]}
        if not thread["is_open"] or not thread_ts:
            return
        overview = await records.overview(request_id)
        asks = bool(unanswered(overview.members, await records.messages([request_id])))
        now = slack_checklist.of(overview, self.names.project, thread["before"], asks)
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
                await self.react(channel, ts, FINISHED)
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
            session |= {"title": asked_for(request.text, 200)} | ({"initiator_user_id": person} if person else {})
        await _try(self.web.api_call("agents.sessions.setStatus", json=session))

    async def place(self, request_id: str) -> tuple[str, str]:
        """The channel of a request, and its thread there: empty while no message has opened one."""
        return self.place_of(await self.backend.records.conversation(request_id) or "")

    def place_of(self, conversation: str) -> tuple[str, str]:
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
        is_pull_news = env.type == "pull.news"
        conversation = env.payload["conversation"] if is_pull_news else await self.backend.records.conversation(env.request_id) or ""
        if not conversation.startswith((f"slack:{self.team}:", TO_OPEN)):
            return await delivery.ack()  # another channel's
        channel, thread = self.place_of(conversation)
        try:
            if is_pull_news:
                await self.post(channel, thread, env.payload["text"], env.payload["person"])
            else:
                await self._post_for_agent(channel, thread, env)
        except SlackApiError as e:
            if e.response["error"] in GONE:
                if is_pull_news:
                    await self.backend.records.unfollow_pull(conversation, env.payload["url"])
                log.error(
                    "slack: cannot post in %s any more (%s), so a message of %s is dropped",
                    channel,
                    e.response["error"],
                    env.request_id or env.from_,
                )
                return await delivery.ack()
            await self._later(delivery, e, int(e.response.headers.get("Retry-After", 0)))
        except Exception as e:
            await self._later(delivery, e)
        else:
            await delivery.ack()

    async def _post_for_agent(self, channel: str, thread: str, env: Envelope) -> None:
        manager = await self.backend.records.first_manager(env.request_id)
        buttons = _buttons(env) if CAN_REACT in self.scopes else []  # an app that is too old to react cannot be tapped either
        text = render(env, is_manager=env.reply_to == manager.id, has_buttons=bool(buttons))
        model = env.payload.get("model")
        footer = model_name(model) if model else ""
        is_hello = not thread and slack_threads.is_hello(env.request_id)
        if is_hello and env.payload.get("failure"):
            return log.error("slack: could not say hello in %s: %s", channel, env.payload.get("summary"))
        if is_hello and (env.message_id or "").startswith(OUTAGE):
            return log.warning("slack: the greeting in %s has to wait: %s", channel, text)
        if is_hello and text:  # the greeting itself opens the thread
            thread = await self.post(channel, None, text, buttons=buttons, footer=footer)
            await self._has_opened(channel, thread, env.request_id)
        else:
            thread = thread or await self._open_thread(channel, env.request_id)
            if text:
                await self.post(channel, thread, text, await self._person(env) if needs_person(env) else None, buttons, footer)
        if env.payload.get("files"):
            await self._share_files(channel, thread, env)
        await self.update(env.request_id)

    async def _open_thread(self, channel: str, request_id: str) -> str:
        """A thread for a request that no person's message started. What people write in it goes to that request."""
        [request] = (await self.backend.records.overview(request_id)).requests
        schedule = re.fullmatch(r"req-(.+)-\d{4}-\d\d-\d\d", request_id)
        what = schedule[1].replace("-", " ").capitalize() if schedule else asked_for(request.text, 100)
        text = f"**{what}**\nThis started by itself in {self.names.project}. Write in this thread to add something or to answer."
        thread = (await self.web.chat_postMessage(channel=channel, markdown_text=text))["ts"]
        await self._has_opened(channel, thread, request_id)
        return thread

    async def _has_opened(self, channel: str, thread: str, request_id: str) -> None:
        await self.backend.records.save_thread(request_id, {"is_open": False})  # nobody waits for it, so it has no checklist
        await self.backend.records.set_conversation(request_id, f"slack:{self.team}:{channel}:{thread}")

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
        await _try(self.post(channel, thread, f"I could not attach {names}: {problem}."))

    async def _later(self, delivery: Delivery, error: Exception, at_least: int = 0) -> None:
        delay = max(at_least, min(5 * 2 ** min(delivery.num_delivered - 1, 10), MAX_RETRY_SECONDS))
        log.warning("slack: could not post a message; trying again in %s s: %s", delay, error)
        await delivery.nak(delay)

    async def _person(self, env: Envelope) -> str | None:
        """Who to tag: whoever wrote last in this thread or, when nobody did, whoever wrote to VD last."""
        thread = await self.backend.records.thread(env.request_id) or {}
        return thread.get("person") or await self.backend.records.last_writer(f"slack:{self.team}:")

    async def post(
        self, channel: str, thread: str | None, text: str, person: str | None = None, buttons: Collection[dict] = (), footer: str = ""
    ) -> str:
        """Returns the time of the first message, which is its id. Without a thread it opens one."""
        parts = split(text)
        for number, part in enumerate(parts, 1):
            content: dict = {"markdown_text": part}
            tag = f"<@{person}>" if person and number == 1 else ""
            is_last = number == len(parts)
            if tag or (is_last and (buttons or footer)):  # these are blocks, and those do not go with markdown_text
                blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": tag}}] if tag else []
                blocks.append({"type": "markdown", "text": part})
                blocks += [{"type": "actions", "elements": buttons}] if buttons and is_last else []
                blocks += [{"type": "context", "elements": [{"type": "mrkdwn", "text": footer}]}] if footer and is_last else []
                said = f"{tag} {part}".strip()
                content = {"text": said[:MOST_FALLBACK] + (slack_threads.MORE if len(said) > MOST_FALLBACK else ""), "blocks": blocks}
            posted = await self.web.chat_postMessage(channel=channel, thread_ts=thread, unfurl_links=False, **content)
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


def _joined(*parts: str | None) -> str:
    return " ".join(part for part in parts if part)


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

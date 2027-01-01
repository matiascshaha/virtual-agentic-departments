"""Reading a channel that VD was asked to listen to, and acting on what is for it without a tag (R79).

What is new in a channel is read from Slack a few seconds after the last message, so a request in three short messages is judged as one.
A model says which messages are for VD and to which thread they belong (runtime/listening.py). Its answer is saved before anything is
done with it, and each thing is done once, so a crash or a restart loses nothing and doubles nothing.

Two kinds of places are read: a channel, and the thread under a message that VD passed on to another thread or asked about. In a thread
where VD works, every message goes to its agent, and nothing has to be judged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Any

from slack_sdk.errors import SlackApiError

from ..backends.base import NobodyAnswers
from ..records.base import PERSON
from ..records.describe import asked_for, first_line
from ..runtime.backlog import unanswered
from ..runtime.listening import SECONDS, Decision, Decisions, Page, Said, Thread, about_message
from ..runtime.sending import wake_manager
from . import slack_checklist
from .at_a_glance import is_status
from .backlog import after_the_word, parse
from .slack_commands import FORK, LISTEN, QUIET, RESTART, STOP_WORDS, plain, pull_to_follow
from .terminal import send_reply

if TYPE_CHECKING:
    from .slack import SlackChannel

SETTLE_SECONDS = 4.0  # without a new message, before a place is read
LONGEST_WAIT = 20.0  # for a place where people go on writing
LOOK_SECONDS = 0.5
FIRST_DELAY, MOST_DELAY = 5.0, 900.0  # seconds between tries, while Claude or Slack does not answer
WHILE_IT_STARTS = 30.0  # the most between tries while no manager runs: a copy that was started for this stops again when it is idle
MOST_TRIES = 5  # to do one thing
TOO_OLD = 24 * 3600  # seconds: an answer to an older message would only surprise people
MOST_READ = 100  # messages
MOST_IN_A_THREAD = 1000  # what Slack gives at once
MOST_BEFORE = 15  # of them, from before the new ones
MOST_THREADS = 12
THREAD_DAYS = 14
LONGEST = 1_500  # characters of one message that the model sees
STATES = {"working": "VD is working on it", "blocked": "waits", "done": "finished", "stopped": "a person stopped it"}
ROUTE = "route"  # how the ids of the buttons that move a message begin
MOST_ON_A_BUTTON = 70  # characters; Slack cuts them at 75
NEW, NOT_FOR_US = "new", "none"
NOT_THEIRS = "(They took this message to another thread, so leave it out where you still can.) It said:\n\n{text}"
THEIRS_AFTER_ALL = "(They say that this is about your work after all.) It says:\n\n{text}"
FROM_CHANNEL = (
    "\n\n(They wrote this in the channel and not in this thread, and VD judged that it is about your work. If it is not, say so in one "
    "sentence and change nothing.)"
)
ON = (
    "From now on I read the new messages in this channel, and answer when one is for me. I start a thread for something new, and pass on what "
    "belongs to a thread that is there. To be sure that I answer, and in a new thread, tag me. To end this, write `!listen off` after my name."
)
SHARED = "People from another company are in this channel, so here I answer only when you tag me."
OFF = "From now on I answer in this channel only when you tag me, and in the threads where I am already."

log = logging.getLogger("vdept")


class NoDecision(Exception):
    """The model answered, and not with something that can be used. That costs money each time."""

    until = ""  # the newest message that it was asked about


class Listener:
    def __init__(self, slack: SlackChannel):
        self.slack, self.records = slack, slack.backend.records
        self._since: dict[str, float] = {}  # a conversation to when its first unread message came
        self._due: dict[str, float] = {}  # and to when it is read
        self._failed: dict[str, int] = {}  # and to how often that failed in a row
        self._unusable: dict[str, int] = {}  # and to how many of those were answers that nobody can use

    def _at(self, channel: str, thread: str = "") -> str:
        return f"slack:{self.slack.team}:{channel}:{thread}"

    # --- turning it on and off ---

    async def turn(self, event: dict, is_on: bool) -> str:
        """Returns what to tell the person."""
        channel = event["channel"]
        if event.get("channel_type") == "im":
            return "In a direct message I answer everything already, without a tag."
        if not is_on:
            await self.records.stop_listening(self._at(channel))
            return OFF
        if await self.slack.is_shared(channel):
            return SHARED
        if await self.records.listening(self._at(channel)) is None:
            await self.records.listen(self._at(channel), {"until": event["ts"]})
        return ON

    async def state(self, conversation: str) -> dict[str, Any] | None:
        """What is kept about a place. The thread that its messages went to may have a new request since, after a `!restart`."""
        state = await self.records.listening(conversation)
        if state and state.get("passed_to"):
            state["passed_to"] = await self.slack.latest(state["passed_to"])
        return state

    async def is_on(self, channel: str) -> bool:
        return await self.records.listening(self._at(channel)) is not None

    # --- when to read ---

    async def hear(self, channel: str, thread: str = "") -> None:
        """A message came that is not addressed to VD."""
        conversation = self._at(channel, thread)
        if await self.records.listening(conversation) is not None:
            now = time.monotonic()
            first = self._since.setdefault(conversation, now)
            self._due[conversation] = min(now + SETTLE_SECONDS, first + LONGEST_WAIT)

    async def run_forever(self) -> None:
        is_ready = False
        while True:
            try:
                if not is_ready:  # what was written or left undone while nobody listened
                    for place in await self.records.all_listening(self._at("").removesuffix(":")):
                        if await self._may_have_news(place):
                            self._due.setdefault(place, time.monotonic() + SETTLE_SECONDS)
                    is_ready = True
            except Exception:
                log.exception("slack: could not see where to listen; trying again")
            for conversation in [place for place, due in self._due.items() if due <= time.monotonic()]:
                self._since.pop(conversation, None)
                due, delay = self._due[conversation], None
                try:
                    await self.read(conversation)
                    self._failed.pop(conversation, None)
                    self._unusable.pop(conversation, None)
                except Exception as e:
                    try:
                        delay = await self._failed_to_read(conversation, e)
                    except Exception:
                        log.exception("slack: could not save that %s was not read; trying again", conversation)
                        delay = FIRST_DELAY
                if self._due[conversation] != due:
                    continue  # more came meanwhile
                if delay is None:
                    del self._due[conversation]
                else:
                    self._due[conversation] = time.monotonic() + delay
            await asyncio.sleep(LOOK_SECONDS)

    async def _may_have_news(self, conversation: str) -> bool:
        """Whether to look at a place when VD starts. Under an old message only when something is left to do: there are more of them each day."""
        _, thread = self.slack.place_of(conversation)
        if not thread or time.time() - float(thread) < THREAD_DAYS * 24 * 3600:
            return True
        return bool((await self.records.listening(conversation) or {}).get("todo"))

    async def _failed_to_read(self, conversation: str, error: Exception) -> float | None:
        """In how many seconds to try again, if at all."""
        from .slack import GONE

        if isinstance(error, SlackApiError) and error.response["error"] in GONE | {"thread_not_found"}:
            log.warning("slack: cannot read %s any more (%s), so nobody listens there", conversation, error.response["error"])
            await self.records.stop_listening(conversation)
            return None
        failed = self._failed[conversation] = self._failed.get(conversation, 0) + 1
        if isinstance(error, NoDecision):
            self._unusable[conversation] = self._unusable.get(conversation, 0) + 1
        if isinstance(error, NoDecision) and self._unusable[conversation] >= MOST_TRIES:
            log.error("slack: nobody could say what is for VD in %s, so the new messages there are left alone: %s", conversation, error)
            del self._failed[conversation], self._unusable[conversation]
            await self._keep(conversation, {"until": error.until, "commands": []})
            return 0.0  # there may be more after those
        delay = min(FIRST_DELAY * 2 ** min(failed - 1, 10), WHILE_IT_STARTS if isinstance(error, NobodyAnswers) else MOST_DELAY)
        log.warning("slack: could not see what is for VD in %s; trying again in %.0f s: %s", conversation, delay, error)
        return delay

    # --- reading ---

    async def read(self, conversation: str) -> None:
        """Judge what is new in a place, and do what follows."""
        state = await self.state(conversation)
        if state is None:
            return
        channel, thread = self.slack.place_of(conversation)
        if await self.slack.is_shared(channel):
            for place in await self.records.all_listening(self._at(channel)):  # the channel, and the threads in it
                await self.records.stop_listening(place)
            return await self.slack.post(channel, None, SHARED)
        has_more = bool(state.get("todo"))  # then something cut this off, and more may have come since
        if not has_more:
            judged = await self._judge(conversation, state)
            if judged is None:
                return
            has_more = judged.pop("has_more")
            if not await self._keep(conversation, judged):
                return
        while await self._do_next(conversation):
            pass
        if has_more:
            await self.read(conversation)

    async def _keep(self, conversation: str, changes: dict[str, Any]) -> bool:
        """Change the state of a place as it is now: someone may have tapped a button while the model was thinking."""
        async with self.slack.one_at_a_time:
            state = await self.records.listening(conversation)
            return state is not None and await self.records.update_listening(conversation, state | changes)

    async def _do_next(self, conversation: str) -> bool:
        """False when nothing is left to do. That is also so when someone turned it off, or when the thread has work of its own now."""
        channel, thread = self.slack.place_of(conversation)
        async with self.slack.one_at_a_time:
            state = await self.state(conversation)
            if state is None or not state["todo"]:
                return False
            todo, *rest = state["todo"]
            try:
                changes = await self._do(conversation, todo, state)
            except Exception:
                todo["tries"] = todo.get("tries", 0) + 1
                if todo["tries"] < MOST_TRIES:
                    await self.records.update_listening(conversation, state)
                    raise
                log.exception("slack: giving up on %s in %s", todo["do"], conversation)
                await self._say_it_failed(channel, thread or todo["messages"][0])
                changes = {}
            state = await self.records.listening(conversation)
            return state is not None and await self.records.update_listening(conversation, state | changes | {"todo": rest})

    async def _say_it_failed(self, channel: str, root: str) -> None:
        try:
            await self.slack.post(
                channel, root, "This did not reach the department, so nobody is working on it. Please write it again and tag me."
            )
        except Exception:
            log.exception("slack: could not say that in %s either", channel)

    async def _judge(self, conversation: str, state: dict[str, Any]) -> dict[str, Any] | None:
        """What to do about the new messages, up to which one that is, and whether there are more. None when there are no new ones."""
        channel, thread = self.slack.place_of(conversation)
        messages = await self._replies(channel, thread) if thread else await self._written(channel, state["until"])
        news = [message for message in messages if float(message["ts"]) > float(state["until"])]
        if not news:
            return None
        news, has_more = news[:MOST_READ], len(news) > MOST_READ
        if thread:
            earlier = [message for message in messages if float(message["ts"]) <= float(state["until"])]
        else:
            earlier = await self._just_before(channel, news[0]["ts"], MOST_READ)
        done = state.get("commands", [])  # what was done already among the new ones
        undecided = [m for m in news if m["ts"] not in done and await self._is_undecided(m, channel, thread)]
        commands = [message for message in undecided if self._is_command(message)]
        todo = [{"do": "start", "messages": [message["ts"]]} for message in commands]
        new = [message for message in undecided if message not in commands]
        if commands and new:  # first what needs no model: it may not answer for a while
            done = done + [message["ts"] for message in commands]
            return {"until": state["until"], "commands": done, "has_more": True, "todo": todo}
        judged = {"until": news[-1]["ts"], "commands": [], "has_more": has_more, "todo": todo}
        if new:
            threads = await self._threads(channel)
            page = await self._page([*earlier, *news], new, threads, thread, state)
            try:
                decisions = await self._ask(page)
            except NoDecision as e:
                e.until = judged["until"]
                raise
            judged["todo"] += self._todo(decisions, new, list(threads), state.get("passed_to"))
        return judged

    async def _written(self, channel: str, since: str) -> list[dict]:
        """What came in a channel after a message, oldest first."""
        oldest = f"{max(float(since), time.time() - TOO_OLD):.6f}"
        found = await self._all(self.slack.web.conversations_history, channel=channel, oldest=oldest, limit=200)
        return sorted(found, key=lambda message: float(message["ts"]))

    async def _just_before(self, channel: str, ts: str, most: int) -> list[dict]:
        """What came in a channel before a message, oldest first."""
        answer = await self.slack.web.conversations_history(channel=channel, latest=ts, limit=most)
        return sorted((m for m in answer["messages"] if float(m["ts"]) < float(ts)), key=lambda message: float(message["ts"]))

    async def _replies(self, channel: str, thread: str) -> list[dict]:
        """What is in a thread, oldest first, without the message that it is under."""
        found = await self._all(self.slack.web.conversations_replies, channel=channel, ts=thread, limit=MOST_IN_A_THREAD)
        return [message for message in found if message["ts"] != thread]

    async def _all(self, method: Callable[..., Awaitable[Any]], **about: Any) -> list[dict]:
        """Slack gives a long list in parts."""
        found, more = [], {}
        while True:
            answer = await method(**about, **more)
            found += answer["messages"]
            cursor = (answer.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                return found
            more = {"cursor": cursor}

    async def _is_undecided(self, message: dict, channel: str, thread: str) -> bool:
        """Whether a person who may use VD wrote it, and nothing has been done about it."""
        ts = message["ts"]
        if not self.slack.is_from_person(message) or self.slack.is_outsider(message):
            return False
        if time.time() - float(ts) > TOO_OLD or self.slack.mention in message.get("text", ""):
            return False
        if not thread and message.get("thread_ts", ts) != ts:
            return False  # an answer in a thread, that was also sent to the channel
        source = f"msg-{channel}-{ts}"
        if await self.records.get_message(source) or await self.records.goal_from(source):
            return False
        return bool(thread) or await self.records.latest_request(self._at(channel, ts)) is None

    def _is_command(self, message: dict) -> bool:
        """What VD does by itself is always for VD."""
        text = self.slack.typed(message)
        words = after_the_word(text)
        is_exact = any(command.fullmatch(text) for command in (LISTEN, QUIET, RESTART, FORK))
        return is_exact or is_status(text) or bool(pull_to_follow(text)) or (words is not None and parse(words) is not None)

    async def _threads(self, channel: str) -> dict[str, Thread]:
        """Where VD works or worked lately in this channel, by request id. Those of other places stay there."""
        threads, project = {}, self.slack.project.project
        for conversation in await self.records.recent_conversations(self._at(channel), THREAD_DAYS, MOST_THREADS):
            request_id = await self.records.latest_request(conversation)
            overview = await self.records.overview(request_id)
            [request], messages = overview.requests, await self.records.messages([request_id])
            [boss] = [member for member in overview.members if member.agent.manager_id is None]
            told = [
                message.text for message in messages if message.recipient == PERSON and not slack_checklist.is_one(message.text, project)
            ]
            last = boss.task.result if boss.task.is_finished and boss.task.result else told[-1] if told else ""
            asks = next(iter(unanswered(overview.members, messages).values()), "")
            state = "waits for a person" if asks else STATES[request.status]
            threads[request_id] = Thread(
                asked_for(request.text, 300), state, first_line(asks, 500), first_line(last, 500) if last != asks else ""
            )
        return threads

    async def _page(self, messages: list[dict], new: list[dict], threads: dict[str, Thread], thread: str, state: dict[str, Any]) -> Page:
        numbers = {}
        for number, request_id in enumerate(threads, 1):
            numbers[(await self.slack.place(request_id))[1]] = number
        messages = [message for message in messages if not self.slack.is_foreign(message)]
        before = [message for message in messages if float(message["ts"]) < float(new[0]["ts"])][-MOST_BEFORE:]
        shown = before + [message for message in messages if float(message["ts"]) >= float(new[0]["ts"])]
        said = [
            Said(
                who=self._who(message),
                text=self._readable(message),
                minutes_ago=max(0, int((time.time() - float(message["ts"])) // 60)),
                thread=numbers.get(message["ts"]),
                is_new=message in new,
            )
            for message in shown
        ]
        ids, passed_to = list(threads), state.get("passed_to")
        under = about_message(state.get("text", ""), ids.index(passed_to) + 1 if passed_to in ids else None) if thread else ""
        people = len({message["user"] for message in messages if self.slack.is_from_person(message)})
        return Page(list(threads.values()), said, under, people)

    def _who(self, message: dict) -> str:
        if message.get("user") == self.slack.bot:
            return "VD"
        return message.get("user", "an app") + (" (may not give VD work)" if self.slack.is_outsider(message) else "")

    def _readable(self, message: dict) -> str:
        text = plain(message.get("text", "").replace(self.slack.mention, "@VD"))
        files = ", ".join(file.get("name") or "a file" for file in message.get("files") or [])
        return text[:LONGEST] + (f" (attached: {files})" if files else "")

    async def _ask(self, page: Page) -> list[Decision]:
        names, bus = self.slack.names, self.slack.backend.bus
        try:
            answer = json.loads(await bus.ask(names.listening(self.slack.target), page.text().encode(), timeout=SECONDS + 15))
        except NobodyAnswers:
            await wake_manager(self.slack.backend, names, self.slack.target)
            raise
        if "problem" in answer:
            raise (NoDecision if answer["has_answered"] else RuntimeError)(answer["problem"])
        return Decisions.model_validate(answer).decisions

    def _todo(self, decisions: list[Decision], new: list[dict], ids: list[str], passed_to: str | None) -> list[dict[str, Any]]:
        """What follows from the decisions, in the order of the messages. One that makes no sense counts as unsure, or as nothing."""
        by_message = {decision.message: decision for decision in decisions}
        todos: list[dict[str, Any]] = []
        of: dict[int, dict[str, Any] | None] = {}  # a message's number to what is done with it
        for number, message in enumerate(new, 1):
            decision, todo = by_message.get(number), None
            if decision is None or decision.do == "nothing":
                of[number] = None
                continue
            found = [ids[n - 1] for n in decision.numbers if 1 <= n <= len(ids)]
            if decision.do == "stop" or re.fullmatch(STOP_WORDS, self.slack.typed(message), re.IGNORECASE):
                todo = {"do": "stop", "requests": found or ([passed_to] if passed_to else ids)}
                if decision.do == "same":  # so the numbers are those of messages
                    what = next((of[n] for n in decision.numbers if of.get(n)), None)
                    if what is None:
                        of[number] = None
                        continue
                    todo = {"do": "stop", "requests": what.get("requests", []), "after": what["messages"][0]}
            elif decision.do == "same":
                earlier = [n for n in decision.numbers if n in of]
                of[number] = todo = of[earlier[0]] if earlier else None
                if todo:
                    todo["messages"].append(message["ts"])
                    continue
                if earlier:
                    continue
                todo = {"do": "start"}
            elif decision.do == "start":
                todo = {"do": "start"}
            elif decision.do == "thread" and len(found) == 1:
                todo = {"do": "add", "request": found[0] if found[0] != passed_to else None}  # None: where the message above it is
            else:
                todo = {"do": "ask", "requests": found or ids}
            of[number] = todo = todo | {"messages": [message["ts"]]}
            todos.append(todo)
        return todos

    # --- doing ---

    async def _do(self, conversation: str, todo: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """Returns what changes in the state of the place."""
        channel, thread = self.slack.place_of(conversation)
        messages = await self._as_now(channel, thread, todo["messages"])
        for message in filter(self._is_command, messages):  # each one by itself, because VD knows it only then
            if answer := await self.slack.pass_on(message, channel, thread or message["ts"], is_for_us=True):
                await self.slack.post(channel, thread or message["ts"], answer)
        messages = [message for message in messages if not self._is_command(message)]
        if not messages:
            return {}  # that was all, or they were deleted meanwhile
        if thread and todo["do"] in ("start", "add"):  # this answers what VD asked about the messages before it
            messages = await self._as_now(channel, thread, state.get("open", [])) + messages
        root = thread or messages[0]["ts"]
        if not thread and await self.records.listening(self._at(channel, root)):
            return {}  # done already, just before a restart
        if todo["do"] != "start" and await self.records.latest_request(self._at(channel, root)):
            return {}  # someone tagged VD there meanwhile
        if todo["do"] == "stop":
            requests = todo["requests"]
            if after := todo.get("after"):  # a message before it, whose place is known by now
                its = self._at(channel, thread or after)
                started = await self.records.latest_request(its) or (await self.state(its) or {}).get("passed_to")
                requests = [started] if started else requests
            await self.offer_to_stop(channel, root, requests)
        elif todo["do"] == "ask":
            await self._ask_person(channel, root, messages, todo["requests"])
            return {"open": [*state.get("open", []), *todo["messages"]]} if thread else {}
        elif todo["do"] == "start":
            earlier = await self._as_now(channel, "", state.get("with", []))  # the rest of what it is under
            await self._start(channel, root, earlier + messages)
        elif todo["do"] == "add":
            to = await self.slack.latest(todo["request"] or state["passed_to"])
            is_new = bool(thread) and state.get("passed_to") != to
            under = await self._as_now(channel, "", [thread, *state.get("with", [])]) if is_new else []
            await self._add(channel, root, under + messages, to, state)
            return {"passed_to": to, "open": [], "moves": state.get("moves", 0) + is_new} if thread else {}
        return {}

    async def _as_now(self, channel: str, thread: str, times: list[str]) -> list[dict]:
        """These messages as they are now, without those that were deleted. People correct what they just wrote."""
        found = []
        if thread:
            found = [message for message in await self._replies(channel, thread) if message["ts"] in times]
        else:
            for ts in times:
                answer = await self.slack.web.conversations_history(channel=channel, latest=ts, inclusive=True, limit=1)
                found += [message for message in answer["messages"] if message["ts"] == ts]
        return [message | {"channel": channel, "channel_type": "channel"} for message in found if self.slack.is_from_person(message)]

    async def _start(self, channel: str, root: str, messages: list[dict]) -> None:
        """A thread of its own for these messages."""
        conversation, times = self._at(channel, root), [message["ts"] for message in messages]
        started, listened = await self.records.latest_request(conversation), await self.records.listening(conversation) or {}
        waiting = {ts for todo in listened.get("todo", []) for ts in todo["messages"]}
        if started is None:
            text = "\n".join(filter(None, (message.get("text", "") for message in messages)))
            files = [file for message in messages for file in message.get("files") or []]
            first = next((message for message in messages if message["ts"] == root), messages[-1])
            answer = await self.slack.pass_on(first | {"text": text, "files": files}, channel, root, is_for_us=True, others=times)
            if answer:
                await self.slack.post(channel, root, answer)
            if (started := await self.records.latest_request(conversation)) is None:
                return  # VD did it at once, such as "status"
        for message in messages:  # so what people write under the others, or change in them, goes the same way
            if message["ts"] != root and message.get("thread_ts", message["ts"]) == message["ts"]:
                await self._remember(channel, message, started)
        for reply in await self._replies(channel, root):  # written under it before it had a request
            was_read = float(reply["ts"]) <= float(listened.get("until", 0)) or reply["ts"] in listened.get("commands", [])
            if (was_read and reply["ts"] not in waiting) or reply["ts"] in times or not await self._is_undecided(reply, channel, root):
                continue
            if answer := await self.slack.pass_on(reply | {"channel": channel, "channel_type": "channel"}, channel, root):
                await self.slack.post(channel, root, answer)

    async def _add(self, channel: str, root: str, messages: list[dict], request_id: str, state: dict[str, Any]) -> None:
        """Pass messages on to another thread, and say so under the first one. ``state`` says where they were before."""
        its_channel, its_thread = await self.slack.place(request_id)
        before, move = state.get("passed_to"), state.get("moves", 0)
        for message in messages:
            if re.fullmatch(STOP_WORDS, self.slack.typed(message), re.IGNORECASE):  # it may have been changed to that
                await self.offer_to_stop(channel, root, [request_id])
            elif before != request_id and await self._is_back(message, root, move, request_id):
                pass
            elif answer := await self.slack.pass_on(message, its_channel, its_thread, note=FROM_CHANNEL):
                await self.slack.post(its_channel, its_thread, answer)
        if before == request_id:
            return
        if before:
            its = [message for message in messages if message.get("thread_ts", message["ts"]) == message["ts"]]
            await self._leave(before, its, root, move)
        [request] = (await self.records.overview(request_id)).requests
        link = self.slack.link_to(its_channel, its_thread)
        title = slack_checklist.escaped(asked_for(request.text, MOST_ON_A_BUTTON))
        where = f"<{link}|{title}>" if self.slack.address else f"*{title}*"
        await self._offer(channel, root, f"I added this to {where}, and go on there.", [("Make it a new thread", NEW)])
        await self._remember_all(channel, root, messages, request_id)

    async def _ask_person(self, channel: str, root: str, messages: list[dict], requests: list[str]) -> None:
        options = []
        for request_id in requests[:3]:
            [request] = (await self.records.overview(request_id)).requests
            options.append((asked_for(request.text, MOST_ON_A_BUTTON), request_id))
        text = "Is this about one of these, or something new?" if options else "Is this for me?"
        await self._offer(channel, root, text, [*options, ("Something new", NEW), ("Not for you", NOT_FOR_US)])
        if await self.records.listening(self._at(channel, root)) is None:
            await self._remember_all(channel, root, messages, None)

    async def offer_to_stop(self, channel: str, root: str, requests: list[str]) -> None:
        """A wrong guess would cut off work, so a person taps."""
        buttons = []
        for number, request_id in enumerate(requests):
            [request] = (await self.records.overview(request_id)).requests
            if request.status not in ("done", "stopped"):
                text = {"type": "plain_text", "text": asked_for(f"Stop: {request.text}", MOST_ON_A_BUTTON)}
                buttons.append({"type": "button", "action_id": f"{slack_checklist.STOP}-{number}", "value": request_id, "text": text})
        text = "Nothing is going on here now."
        if buttons:
            text = f"{'Which one should I' if len(buttons) > 1 else 'Should I'} stop{'' if len(buttons) > 1 else ' this'}? Please tap it."
        await self._post(channel, root, text, buttons[:5])

    async def _offer(self, channel: str, root: str, text: str, options: list[tuple[str, str]]) -> None:
        buttons = [
            {
                "type": "button",
                "action_id": f"{ROUTE}-{number}",
                "value": json.dumps({"to": to}),
                "text": {"type": "plain_text", "text": label},
            }
            for number, (label, to) in enumerate(options)
        ]
        await self._post(channel, root, text, buttons)

    async def _post(self, channel: str, root: str, text: str, buttons: list[dict]) -> None:
        blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
        blocks += [{"type": "actions", "elements": buttons}] if buttons else []
        await self.slack.web.chat_postMessage(channel=channel, thread_ts=root, text=text, blocks=blocks, unfurl_links=False)

    async def _remember_all(self, channel: str, root: str, messages: list[dict], request_id: str | None) -> None:
        """Listen under each of these messages of the channel. The first one leads: its buttons are for all of them."""
        others = [message for message in messages if message["ts"] != root and message.get("thread_ts", message["ts"]) == message["ts"]]
        for message in messages:
            if message["ts"] == root:
                await self._remember(channel, message, request_id, [other["ts"] for other in others])
        for message in others if request_id else []:
            await self._remember(channel, message, request_id)

    async def _remember(self, channel: str, message: dict, request_id: str | None, others: Collection[str] = ()) -> None:
        """Listen under a message too, and keep where it went."""
        conversation = self._at(channel, message["ts"])
        if await self.records.latest_request(conversation):
            return
        known = await self.records.listening(conversation) or {"until": message["ts"], "todo": []}
        about = {"text": first_line(self._readable(message), LONGEST), "with": list(others), "passed_to": request_id}
        await self.records.listen(conversation, known | about)
        self._due.setdefault(conversation, time.monotonic() + SETTLE_SECONDS)  # for what was written there meanwhile

    async def has_own_thread(self, conversation: str) -> None:
        """Someone made a request under a message that VD had passed on to another thread, or asked about."""
        channel, root = self.slack.place_of(conversation)
        state = await self.state(conversation)
        if state is None:
            return
        if state.get("passed_to"):
            its = await self._as_now(channel, "", [root, *state["with"]])
            await self._leave(state["passed_to"], its, root, state.get("moves", 0))
        await self.records.stop_listening(conversation)

    async def _leave(self, request_id: str, messages: list[dict], root: str, move: int) -> None:
        """Tell a thread's agent that messages which were passed on to it were not for it. An agent that has finished is left alone.
        ``move`` counts the moves of what is under ``root``, so that it hears of each one once."""
        boss = await self.records.first_manager(request_id)
        for message in messages:
            message_id = _about_move("elsewhere", message, boss.id, root, move)
            if (await self.records.latest_task(boss.id)).is_finished or await self.records.get_message(message_id):
                continue
            text = NOT_THEIRS.format(text=self.slack.typed(message))
            await send_reply(self.slack.backend, self.slack.names, self.slack.managers, boss.id, text, message_id, can_answer=False)

    async def _is_back(self, message: dict, root: str, move: int, request_id: str) -> bool:
        """Give a message back to an agent that was told to leave it out. False when it was not."""
        boss = await self.records.first_manager(request_id)
        lefts = [await self.records.get_message(_about_move("elsewhere", message, boss.id, root, earlier)) for earlier in range(move)]
        if not any(lefts):
            return False
        message_id = _about_move("back", message, boss.id, root, move)
        if await self.records.get_message(message_id) is None:
            text = THEIRS_AFTER_ALL.format(text=self.slack.typed(message))
            await send_reply(self.slack.backend, self.slack.names, self.slack.managers, boss.id, text, message_id)
            await self.slack.follow(request_id, message)
        return True

    async def routed(self, channel: str, root: str, value: str) -> bool:
        """Someone tapped where a message belongs. False when that is settled already."""
        to, conversation = json.loads(value)["to"], self._at(channel, root)
        state = await self.state(conversation)
        if state is None or await self.records.latest_request(conversation):
            return False
        to, passed_to = to if to in (NEW, NOT_FOR_US) else await self.slack.latest(to), state.get("passed_to")
        if to == passed_to and not state.get("open"):
            return False
        messages = await self._as_now(channel, "", [root, *state["with"]]) if to != passed_to else []
        messages += await self._as_now(channel, root, state.get("open", []))  # what was written under it and VD asked about
        if to == NEW and messages:
            await self._start(channel, root, messages)
        elif to != NOT_FOR_US and messages:
            await self._add(channel, root, messages, to, state)
            moves = state.get("moves", 0) + (to != passed_to)
            await self.records.update_listening(conversation, state | {"passed_to": to, "open": [], "moves": moves})
        elif passed_to:
            await self.records.update_listening(conversation, state | {"open": []})
        else:
            await self.records.stop_listening(conversation)
        return True

    async def before(self, channel: str, ts: str) -> list[dict]:
        """What was written in the channel just before a message that starts a thread, so that "fix that" makes sense."""
        said = await self._just_before(channel, ts, MOST_BEFORE + 1)
        return [message for message in said if float(ts) - float(message["ts"]) < TOO_OLD][-MOST_BEFORE:]


def _about_move(what: str, message: dict, agent_id: str, root: str, move: int) -> str:
    """The id of what an agent hears about a move, so that it hears it once."""
    return f"msg-{message['channel']}-{message['ts']}-{what}-{agent_id}-{root}-{move}"

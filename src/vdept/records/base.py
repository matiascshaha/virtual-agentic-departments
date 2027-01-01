"""The central record of requests, agents, tasks, runs, messages and sessions, and the lock on each agent (R48).

Postgres keeps it; the in-memory version is for tests. A machine that works as an agent holds
the agent's lock. Every change to that agent's records checks the lock in the same step, so a
machine that lost it can change nothing.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, NamedTuple, Protocol

from ..messages.envelope import new_id

LOCK_SECONDS = 30.0
RENEW_SECONDS = 10.0
RESEND_AFTER_SECONDS = 5.0  # a task without sent_at is younger than this while its sender is still at it
PERSON = "person"  # who sends or gets a message, when it is not an agent
GITHUB = "github"  # who sends the news about a pull request (R51)
NEW_HOURS = 24  # an older request without a thread is from before channels kept one
RECENT_DAYS = 7  # how long the overview shows what is finished
MAIN = "main"  # the part of a session that is the agent itself
UNKNOWN_RESET_SECONDS = 5 * 3600.0  # how long a usage limit of the Claude plan lasts when Claude does not say it
STOPPED = "The person stopped this before it was done. What was built so far is on the branch."
SAME_LIMIT_SECONDS = 30 * 60.0  # reset times closer than this are about the same limit

Status = Literal["waiting", "working", "blocked", "done"]
RunResult = Literal["done", "blocked", "failed", "crashed", "stopped"]
StepStatus = Literal["to do", "working", "done"]
Place = Literal["turn", "task", "waiting"]  # a manager's turn, a worker's task, or a worker that waits for an answer


@dataclass
class Step:
    """One line of a manager's plan, as the person sees it (R67)."""

    name: str
    status: StepStatus
    owner: str = ""  # as the plan says it: an agent's id, or words


@dataclass
class Agent:
    """One agent at work: a role that was given a piece of a request. Any machine can take it on."""

    id: str
    request_id: str
    role: str
    branch: str
    manager_id: str | None = None  # the agent that started it; None for the request's first manager
    name: str = ""  # for people to read; nothing looks an agent up by it
    status: Status = "waiting"
    failed_starts: int = 0  # times in a row its workspace could not be prepared
    machine: str | None = None  # which machine holds the lock now
    steps: list[Step] = field(default_factory=list)  # of a manager's plan

    @property
    def label(self) -> str:
        return f"{self.id} ({self.name})" if self.name else self.id


@dataclass
class Task:
    agent_id: str
    instructions: str
    details: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: new_id("task"))
    status: Status = "waiting"
    result: str = ""
    is_sent: bool = False
    is_finished: bool = False  # a blocked scope is not finished: it goes on once it has its answer
    tries: int = 0  # times a worker started on it


@dataclass
class Run:
    """One time that Claude was started for an agent, one review of a pull request (R40), or one look at a Slack channel (R79)."""

    role: str
    version: str  # of the role's file, or the model that read a channel
    machine: str
    agent_id: str | None  # None for the reviewer and for reading a channel, which are on no request
    task_id: str | None = None  # None when a manager reads a message or a report
    about: str = ""  # "code review" of the agent's change (R50), the pull request that the reviewer looked at, or LISTENING
    max_usd: float | None = None  # its limits, to estimate a cost that nobody reported (R62)
    max_seconds: float | None = None
    id: str = field(default_factory=lambda: new_id("run"))
    started_at: datetime | None = None
    seconds: float | None = None  # so far, or until it ended or was cut off
    result: RunResult | None = None  # None while it runs
    error: str = ""
    cost_usd: float | None = None  # None when unknown: Claude tells the cost at the end


@dataclass
class Message:
    """What one agent says to another, or an agent and the person to each other."""

    request_id: str
    sender: str  # an agent's id, or PERSON
    recipient: str  # the same
    text: str
    expects_reply: bool = False  # whether the sender waits for an answer
    id: str = field(default_factory=lambda: new_id("msg"))
    is_sent: bool = False
    is_read: bool = False  # never set for the person: VD cannot know
    created_at: datetime | None = field(default=None, compare=False)
    options: list[str] = field(default_factory=list)  # the answers that the person can choose from
    files: list[File] = field(default_factory=list)  # for the person (R71). Read back without their content
    model: str = ""  # the one that wrote it, for the person (R74). Empty when VD itself did

    @property
    def can_answer(self) -> bool:
        """Whether the person wrote this to the agent. A note, such as that they changed an earlier message, leaves a question open."""
        return self.sender == PERSON and self.expects_reply

    def as_task(self, earlier: list[Task]) -> Task:
        """The next task of an agent that had finished, in the repos and files of its earlier tasks. ``answer_to`` is who gets the
        result."""
        before = {key: list(dict.fromkeys(each for task in earlier for each in task.details.get(key) or [])) for key in ("repos", "files")}
        details = {"from": self.sender, **before}
        return Task(self.recipient, self.text, details | ({"answer_to": self.sender} if self.expects_reply else {}))


GONE = "gone"  # the key of that news
VD_MERGES = "vd-merges"  # the same for: VD merges it, and not the person (runtime/merging.py)
FOR_PERSON = "for-person"  # and for: VD would, but this one is for the person after all


@dataclass
class Pull:
    """A pull request that an agent opened, and what was told about it (R51)."""

    url: str
    agent_id: str  # who hears about it: the last agent that handed in work on it
    repo: str  # its name in the project
    number: int
    branch: str
    commit: str  # the last one that passed the checks and the review, or that a manager let through
    status: Literal["open", "merged", "closed"] = "open"
    is_held: bool = False  # we made it a draft, because what was pushed last did not pass
    told: list[str] = field(default_factory=list)  # keys of the news that was told
    failed_rounds: int = 0  # times in a row that checks or a bot found something wrong
    has_passed: bool = False  # whether that commit passed. False when a manager let it through

    @property
    def is_gone(self) -> bool:
        """Its repo left the organization, so nobody waits for it. It stays open, because the repo can come back."""
        return GONE in self.told

    @property
    def is_for_person(self) -> bool:
        """Whether the person merges it."""
        return VD_MERGES not in self.told or FOR_PERSON in self.told


class FailedJob(NamedTuple):
    workflow_id: int
    name: str  # empty when the workflow file itself is broken
    run_id: int


@dataclass
class FollowedPull:
    """A pull request whose news a person wants to hear in a conversation (R75). It does not have to be one of VD's."""

    conversation: str
    url: str
    person: str | None = None  # who asked, as the channel knows them
    told: list[str] | None = None  # None until the first look


@dataclass
class MainFailure:
    """One time that failing checks on a repo's main branch put a manager to work (R63)."""

    repo: str  # its name in the project
    number: int  # 1 for the repo's first
    jobs: list[FailedJob]
    request_id: str
    seconds_ago: float = field(default=0.0, compare=False)


@dataclass
class Member:
    agent: Agent
    task: Task  # its latest
    is_open: bool  # whether it still has a task to report on
    runs: list[Run] = field(default_factory=list)  # oldest first

    @property
    def state(self) -> str:
        if self.agent.failed_starts:
            return "cannot start"
        if self.agent.status != "working":
            return "waiting" if self.task.status == "waiting" else self.agent.status
        return "working" if self.agent.machine else "no machine"


@dataclass
class File:
    """Something attached to a message, by a person or by an agent."""

    id: str
    name: str
    content: bytes = b""


def note_for_manager(message: Message, manager_id: str) -> Message:
    """What the first manager hears when the person makes a stopped request go on by writing to another of its agents."""
    text = f"(They wrote this to agent {message.recipient}, which sees to it. The rest of the work is yours.)\n\n{message.text}"
    return Message(message.request_id, PERSON, manager_id, text, expects_reply=True, id=note_id(message.id))


def note_id(message_id: str) -> str:
    return f"{message_id}-for-the-manager"


@dataclass
class Stop:
    """Whether a person stopped a request (R68)."""

    is_stopped: bool = False
    count: int = 0  # times it was stopped, so work that is going can tell that this happened meanwhile
    resumed_by: str | None = None  # the message after which it last went on


@dataclass
class Request:
    id: str
    text: str
    status: str  # "stopped" while a person has stopped it
    by_itself: bool = False  # nobody asked for it at that moment: a goal, a schedule or an event started it


@dataclass
class Goal:
    """Something the person wants done, on the list that VD works through (R61)."""

    number: int
    text: str
    conversation: str | None = None
    request_id: str | None = None  # None while it waits for its turn
    source: str | None = None  # the message that added it


@dataclass
class Overview:
    requests: list[Request]  # newest first
    members: list[Member]  # every agent on these requests, oldest first
    open_pulls: list[Pull] = field(default_factory=list)  # their pull requests that wait to be merged, oldest first
    reviews: list[Run] = field(default_factory=list)  # and readings of channels (R79), oldest first; empty for one request
    paused_for: float = 0.0  # seconds until the department tries again, after it reached the Claude plan's usage limit


@dataclass(frozen=True)
class Lock:
    agent_id: str
    number: int


def share_files(some: Sequence[str], others: Sequence[str]) -> bool:
    """Whether a file or folder of one list is, holds or is in one of the other."""
    pairs = ((one.split("/"), other.split("/")) for one in some for other in others)
    return any(one[: len(other)] == other[: len(one)] for one, other in pairs)


@dataclass(frozen=True)
class AtWork:
    """Another agent that has a place now, or waits for an answer."""

    id: str
    place: Place
    files: list[str]


def has_place_for_task(task: Task, others: list[AtWork], most: int) -> bool:
    """Whether a worker can start on this task (R64). One place is left for managers. An agent that waits for the answer to a
    question does not keep back the one that answers it."""
    working = [other for other in others if other.place != "waiting"]
    if len(working) >= most or sum(other.place == "task" for other in working) >= most - 1:
        return False
    in_the_way = [other for other in others if other.place != "waiting" or other.id != task.details.get("answer_to")]
    return not any(share_files(task.details.get("files") or [], other.files) for other in in_the_way)


def has_place_for_turn(others: list[AtWork], most: int) -> bool:
    """Whether a manager can take its turn. One always can, because workers that come back from a wait can fill every place."""
    return sum(other.place != "waiting" for other in others) < most or not any(other.place == "turn" for other in others)


def which_limit(now: float, before: tuple[float, float] | None, resets_at: float | None) -> tuple[bool, float]:
    """Whether a usage limit is another one than the person was told about, and when it resets. ``before`` is when the last pause ended,
    and when the limit that was told resets. All in seconds since 1970."""
    reset_at = now + UNKNOWN_RESET_SECONDS if resets_at is None else resets_at
    if before is None:
        return True, reset_at
    paused_until, told = before
    if now > paused_until + SAME_LIMIT_SECONDS:
        return True, reset_at  # the agents worked in between, so that one was lifted before its time
    return told < now if resets_at is None else told + SAME_LIMIT_SECONDS < resets_at, reset_at


class LockLost(Exception):
    """Another machine has taken over this agent."""

    def __init__(self, lock: Lock):
        super().__init__(f"this machine no longer holds the lock on {lock.agent_id}")


LISTENING = "reading a channel"  # what such a run is about (R79)


class TooManyOpen(Exception):
    """The manager already has as many agents at work as it may have."""


class Records(Protocol):
    async def create_request(
        self,
        text: str,
        manager: Agent,
        task: Task,
        conversation: str | None = None,
        by_itself: bool = False,
        model: str | None = None,
        instead_of: str | None = None,
    ) -> bool:
        """Save a request together with its first manager and that manager's task. False if its id is taken: nothing changes then.
        ``instead_of`` is the request whose goal it takes over, if that has one."""

    async def set_model(self, request_id: str, model: str | None) -> None:
        """The model that every agent of a request uses from its next run on. None: each agent's own."""

    async def model(self, request_id: str) -> str | None: ...

    async def latest_request(self, conversation: str) -> str | None:
        """The id of the newest request that was sent in this conversation (R47)."""

    async def conversation(self, request_id: str) -> str | None:
        """Where a request was sent from, so that its channel can answer there."""

    async def set_conversation(self, request_id: str, conversation: str) -> None:
        """Where a request goes on, when it did not start from a person's message."""

    # Stop (R68). What a person writes to a stopped request makes it go on, in ``add_message``, and its first
    # manager always hears of it.
    async def stop(self, request_id: str, managers: Collection[str], is_late: bool = False) -> bool:
        """End the open tasks of the request's workers as blocked, and let nobody start on it. A lower manager keeps its scope, blocked until
        its manager writes to it. The machines at work see it and cut their runs off. False when it was done or stopped already. ``is_late`` only ends tasks that were given out just before the stop, and
        does nothing when the person wrote again since."""

    async def stopped(self, request_id: str) -> Stop: ...

    # What a channel keeps about a request, such as the message that shows its progress (R67). Only the channel reads it.
    async def save_thread(self, request_id: str, thread: dict[str, Any]) -> None: ...

    async def thread(self, request_id: str) -> dict[str, Any] | None: ...

    async def open_threads(self, prefix: str) -> list[str]:
        """The requests in conversations that start with ``prefix`` whose thread has a true ``is_open``, and new ones without a thread."""

    async def recent_conversations(self, prefix: str, days: int, most: int) -> list[str]:
        """Conversations that start with ``prefix`` and in which a request was made, written to or finished lately, the last one first."""

    # Where a channel reads what nobody tagged it in (R79), and what it still has to do there. Only the channel reads the state.
    async def listen(self, conversation: str, state: dict[str, Any]) -> None:
        """Start, or start again."""

    async def listening(self, conversation: str) -> dict[str, Any] | None: ...

    async def update_listening(self, conversation: str, state: dict[str, Any]) -> bool:
        """False, and nothing changes, when it ended in the meantime."""

    async def stop_listening(self, conversation: str) -> None: ...

    async def all_listening(self, prefix: str) -> list[str]: ...

    async def last_writer(self, prefix: str) -> str | None:
        """The ``person`` of the newest thread in these conversations that has one."""

    # Files that people attach, by conversation. One is saved once.
    async def save_files(self, conversation: str, files: Sequence[File]) -> None: ...

    async def files(self, conversation: str) -> list[File]:
        """Without their content, oldest first."""

    async def file_content(self, conversation: str, file_id: str) -> bytes: ...

    async def message_files(self, message_id: str) -> list[File]:
        """What an agent attached to a message for the person, with the content."""

    async def latest_dated(self, prefix: str) -> str | None:
        """The newest request id made of this prefix and a date, such as req-maintenance-2026-12-23 (R39)."""

    async def first_manager(self, request_id: str) -> Agent | None: ...

    async def get_agent(self, agent_id: str) -> Agent | None: ...

    async def get_task(self, task_id: str) -> Task | None: ...

    async def request_status(self, request_id: str) -> str | None: ...

    async def latest_task(self, agent_id: str) -> Task | None: ...

    async def team(self, manager_id: str) -> list[Member]:
        """The agents this one started, oldest first."""

    async def overview(self, request_id: str | None = None) -> Overview:
        """One request; or the open ones, what finished in the last RECENT_DAYS days."""

    async def unfinished(self, role: str) -> list[str]:
        """Agents of a role that are not done and that no machine holds."""

    # The backlog (R61).
    async def add_goal(self, text: str, conversation: str | None = None, source: str | None = None) -> Goal | None:
        """Put a goal at the end of the list. ``source`` is the message it came from: None if that one has added a goal already."""

    async def goals(self) -> list[Goal]:
        """The goals that are being worked on, oldest first, and then those that wait, in their order."""

    async def change_goal(self, number: int, text: str) -> bool:
        """This and the next one are only for a goal that has not started."""

    async def move_goal(self, number: int, place: int) -> bool: ...

    async def add_to_goal(self, conversation: str, text: str, source: str) -> Goal | None:
        """Add to the text of the goal that waits and was written in this conversation. The message ``source`` adds once."""

    async def goal_from(self, source: str) -> Goal | None:
        """The goal that a message added, or added to."""

    async def remove_goal(self, number: int) -> Goal | None:
        """Take it off the list. The request of a goal that has started goes on."""

    async def start_goal(self, number: int, manager: Agent, task: Task, seen: Collection[str]) -> Task | None:
        """Make a request of a goal, in one step, and return the task to send. None if it has started or was removed, or if the
        requests of the goals that are worked on are not the ones the caller has ``seen``: another machine was first."""

    # The daily limit (R62). A day starts at midnight in the given time zone.
    async def spent_today(self, time_zone: str) -> float:
        """What the runs that started today and have ended cost. An unknown cost is estimated from how long the run took."""

    async def started_by_itself(self, request_id: str) -> bool: ...

    async def may_wait(self, request_id: str, time_zone: str) -> bool:
        """Whether a request stops at the limit: it started by itself, and the person has not written to it today."""

    async def hold_task(self, task_id: str) -> None:
        """Keep a task that was sent, to send it again when there is room."""

    async def due_tasks(self, asked_today_in: str | None = None) -> list[tuple[Task, datetime]]:
        """The tasks on hold, each for one caller, who sends it and then calls ``task_resent``. If that never happens, the task is due
        again after a minute. With a time zone, only those of requests that do not stop at the limit."""

    async def task_resent(self, task_id: str, claimed: datetime) -> None: ...

    async def add_notice(self, message: Message) -> bool:
        """Save a message to the person that VD writes itself. False if it was saved before, by its id."""

    # Sending: a task is saved first and sent after, so a crash in between loses nothing.
    async def unsent(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Task]: ...

    async def mark_sent(self, task_id: str) -> None: ...

    async def unsent_messages(self, older_than: float = RESEND_AFTER_SECONDS) -> list[Message]: ...

    async def mark_message_sent(self, message_id: str) -> None: ...

    # Messages. One for an agent with open work is mail. For an agent that has finished, it becomes the next task: the
    # agent goes on with its memory, and its request is open again. Either way the answer is what to send now.
    async def get_message(self, message_id: str) -> Message | None: ...

    async def add_message(self, message: Message, lock: Lock | None = None) -> Task | Message:
        """An agent needs its lock to write. The person has none, and what they write counts as asking for the work today (R62). It
        also makes a stopped request go on."""

    # The lock: it runs out unless it is renewed. A run that has not ended when the lock changes hands has crashed.
    async def take(self, agent_id: str, machine: str) -> Lock | None: ...

    async def renew(self, lock: Lock) -> bool: ...

    async def release(self, lock: Lock) -> None: ...

    # Changes. Each raises LockLost, and changes nothing, when the lock has been taken over.
    async def start(self, lock: Lock, agent: Agent, task: Task, limit: int | None = None) -> None:
        """Give a task to an agent, new or known. Raises TooManyOpen when ``limit`` others have not reported back."""

    async def mark_read(self, lock: Lock, message_ids: list[str]) -> None: ...

    async def save_steps(self, lock: Lock, steps: Sequence[Step]) -> None: ...

    async def begin(self, lock: Lock, task_id: str) -> None:
        """Mark the agent, its task and, for a first manager, the request as being worked on."""

    # Places (R64): how many agents work at once, over all machines. Only an agent whose lock is held has one, so the place of a
    # machine that died is free again when its lock runs out.
    async def start_task(self, lock: Lock, task_id: str, most: int) -> Task | None:
        """Give a worker a place and begin its task, as one more try. None, and nothing changes, when it has to wait: for an earlier
        task of its own, for a place, or for another worker that is in the same files."""

    async def take_place(self, lock: Lock, most: int) -> bool:
        """A place for one turn of a manager."""

    async def set_place(self, lock: Lock, place: Place | None) -> None: ...

    async def files_in_use(self) -> dict[str, list[str]]:
        """The files that workers are in now, by the worker's id."""

    async def note(self, lock: Lock, task_id: str, details: dict[str, Any]) -> None:
        """Add to a task's details."""

    # The usage limit of the Claude plan (R64). It stops every agent at the same time, so there is one pause for all.
    async def pause(self, lock: Lock, resets_at: float | None, shortest: float, longest: float, tell: Message) -> Message | None:
        """Pause until the limit resets, between ``shortest`` and ``longest`` seconds from now, and count the agent's tries as one.
        ``tell`` is saved, and returned to be sent, only when nobody was told about this limit yet."""

    async def pause_ends_in(self) -> float | None:
        """Seconds until the pause ends, below 0 when it is over. None when there never was one."""

    async def report(
        self,
        lock: Lock,
        task_id: str,
        status: Literal["blocked", "done"],
        result: str,
        *,
        finished: bool,
        agent_status: Status,
        details: dict[str, Any] | None = None,
        following: tuple[Agent, Task] | None = None,
        read: str | None = None,
        tell: Sequence[Message] = (),
    ) -> list[Task | Message]:
        """Save how a task went. In the same step: the agent and task that the result goes on to, the message that led to
        it as read, and messages about it. Returns what to send now: those messages, and the next task of a worker
        that got a message too late to read it. A manager gets that from ``close``."""

    async def close(self, lock: Lock) -> Task | None:
        """Mark a manager as done and, for a first manager, the request. If a message came too late for it to read, that
        is its next task instead, and the task is returned."""

    async def set_failed_starts(self, lock: Lock, count: int) -> None: ...

    # Pull requests (R51).
    async def save_pull(self, pull: Pull, lock: Lock) -> None:
        """Save a pull request that was opened or changed. What was told about it before stays."""

    async def pulls(self, request_id: str) -> list[Pull]:
        """Every pull request of a request, oldest first."""

    async def due_pulls(self, every: float) -> list[Pull]:
        """The open pull requests nobody has looked at for ``every`` seconds. They count as looked at from now on, so
        however many machines ask, GitHub is asked about each one once. Those of a stopped request are left alone."""

    async def update_pull(self, pull: Pull, told_before: list[str], tell: Sequence[Message] = ()) -> list[Task | Message]:
        """Save the news about a pull request together with the messages that tell it, and return what to send now.
        When another machine was first, nothing changes and the answer is empty."""

    # Failing checks on a main branch (R63). Each is saved in one step with what it leads to. When another machine was
    # first, its number is taken: nothing changes, and the answer is False or None.
    async def follow_pull(self, followed: FollowedPull) -> bool:
        """Tell a conversation from now on what happens to a pull request (R75). Returns False when it is told already."""

    async def followed_pulls(self, conversation: str) -> list[FollowedPull]: ...

    async def due_followed(self, every: float) -> list[FollowedPull]:
        """Those that nobody looked at for this many seconds. Each goes to one caller."""

    async def update_followed(self, followed: FollowedPull) -> None:
        """Save what was told. Nothing happens when a person ended it in the meantime."""

    async def unfollow_pull(self, conversation: str, url: str) -> None: ...

    async def main_failures(self, repo: str) -> list[MainFailure]:
        """Newest first."""

    async def start_for_failure(self, failure: MainFailure, manager: Agent, task: Task, conversation: str | None = None) -> bool:
        """Start a request, as ``create_request`` does."""

    async def tell_about_failure(self, failure: MainFailure, message: Message) -> Task | Message | None:
        """Write to a manager, as ``add_message`` does, and return what to send now."""

    # Runs.
    async def start_run(self, run: Run, lock: Lock) -> None: ...

    async def end_run(self, run_id: str, result: RunResult, cost_usd: float | None, error: str = "", *, lock: Lock) -> None: ...

    async def add_review(self, run: Run) -> None:
        """A review of a pull request by the reviewer, or a reading of a channel, saved once it has ended. No request has it, so it needs
        no lock."""

    # Sessions (R32): what an agent and Claude said and did, entry by entry. ``part`` is MAIN, or a helper agent that
    # Claude started itself. Saving adds only entries it does not have yet: an entry with a ``uuid`` is saved once.
    async def save_session(self, lock: Lock, part: str, entries: list[dict[str, Any]]) -> None: ...

    async def load_session(self, agent_id: str, part: str) -> list[dict[str, Any]] | None:
        """None when nothing was ever saved."""

    async def session_parts(self, agent_id: str) -> list[str]: ...

    # A worker's work that is not pushed yet (R35), by repo: only the last copy. It goes away once the task is finished.
    async def keep_unpushed(self, lock: Lock, task_id: str, repo: str, bundle: bytes) -> None: ...

    async def unpushed(self, task_id: str) -> dict[str, bytes]:
        """Also what the agent left when a person stopped its task before this one (R68)."""

    # For the live page (R36).
    async def messages(self, request_ids: list[str]) -> list[Message]:
        """Everything that was said on these requests, oldest first."""

    async def last_entries(self, agent_ids: list[str], count: int) -> dict[str, list[dict[str, Any]]]:
        """The newest ``count`` entries of each agent's own session, oldest first. An agent without any is left out."""

    async def aclose(self) -> None: ...

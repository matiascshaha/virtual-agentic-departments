"""A worker's mail: messages sent to it while it works (R45).

A manager gets each message as a new turn. A worker has one long run instead, so the harness
asks for new mail after each tool call and before the run ends. Mail is acknowledged only once
the run has succeeded, so a retry, or the copy that takes over after a crash, gets it again.
"""

from __future__ import annotations

from ..messages.envelope import Envelope
from ..records.base import GITHUB, PERSON, Message
from .shared import Turn, log

CHECK_SECONDS = 0.1  # added to every tool call, so keep it short

INTRO = (
    "New mail for you, sent while you were working. If it changes your task, change course now. "
    "If you already called finish_task and your result changes, call it again.\n\n"
)


async def next_message(turn: Turn, timeout: float) -> str | None:
    """The next message this run has not seen, or None if none comes within ``timeout``."""
    names = turn.rt.names
    while True:
        delivery = await turn.rt.backend.bus.pull(names.mailbox(turn.me.id), names.mailbox_consumer(turn.me.id), timeout)
        if delivery is None:
            return None
        try:
            env = Envelope.from_bytes(delivery.data)
        except ValueError:
            log.error("%s: dropping mail that is not a valid envelope", turn.me.id)
            await delivery.ack()
            continue
        message = None
        if env.message_id:
            message = await turn.rt.records.get_message(env.message_id)
            if message is None or message.is_read:  # read by an earlier run, or sent twice
                await delivery.ack()
                continue
        key = env.message_id or env.id
        seen = key in turn.mail  # unacknowledged mail comes back during a long run
        turn.mail[key] = delivery
        if not seen:
            return render(env, message)


async def new_mail(turn: Turn) -> str:
    """Every new message, as text for the agent; empty when there is none."""
    if turn.reading_mail.locked():
        return ""  # send_message is waiting for a reply, and gets the next message itself
    messages: list[str] = []
    async with turn.reading_mail:
        try:
            while (message := await next_message(turn, CHECK_SECONDS)) is not None:
                messages.append(message)
        except Exception:  # a mailbox that cannot be read must not stop the work
            log.exception("%s: could not read mail; trying again after the next step", turn.me.id)
    return INTRO + "\n\n".join(messages) if messages else ""


async def acknowledge_mail(turn: Turn) -> None:
    if not turn.mail:
        return
    try:
        await turn.rt.records.mark_read(turn.lock, list(turn.mail))
        for delivery in turn.mail.values():
            await delivery.ack()
    except Exception:  # the work is done: seeing a message twice is better than doing the task twice
        log.exception("%s: could not acknowledge mail", turn.me.id)


def render(env: Envelope, message: Message | None) -> str:
    text = message.text if message else env.payload.get("summary", "")
    if message and message.sender == PERSON:
        return f"The person wrote:\n{text}"
    if message and message.sender == GITHUB:
        return text
    sender = f"{env.from_} (agent {env.reply_to})" if env.reply_to else env.from_
    if env.type in ("task.done", "task.blocked"):
        return f"{sender} reports {env.type.removeprefix('task.')}:\n{text}"
    return f"Message from {sender}:\n{text}"

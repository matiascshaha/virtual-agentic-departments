"""VD reads a channel without being tagged, and finds the thread that each message belongs to (R79). Only some people may use it (R80)."""

# ruff: noqa: F811  the fixtures come from test_slack

from __future__ import annotations

import asyncio
import importlib
import json
import random
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from conftest import make_runtime
from test_flow import running
from test_pull_requests import until as until_true
from test_slack import DONE, _is_checklist, backend, connected, workspace  # noqa: F401  two fixtures

from vdept.channels import slack_listening
from vdept.channels.slack_listening import NOT_THEIRS, OFF, ON
from vdept.harness.scripted import LimitReached
from vdept.records.base import LISTENING, PERSON

C = "C1"
LINE = re.compile(r'^\[(\d+)\] (\S+), \d+ min ago: "(.*)"$', re.MULTILINE)


async def until(check, is_right=bool):
    """What ``check`` finds, once that is right."""
    found = []

    async def is_there() -> bool:
        found.append(await check())
        return is_right(found[-1])

    await until_true(is_there)
    return found[-1]


class Judge:
    """Stands in for the model that sorts the messages. ``rules`` are words in a message to what it decides, with the words of a thread."""

    def __init__(self, rules: dict[str, tuple]):
        self.rules, self.pages = rules, []
        self.fail: list[Exception] = []  # for the next questions

    def __call__(self, question):
        page = question.prompt
        if "<threads>" not in page:
            return {"passes": True}  # another question than ours
        self.pages.append(page)
        if self.fail:
            raise self.fail.pop(0)
        decisions = []
        for number, _, text in LINE.findall(page):
            do, *places = next((rule for words, rule in self.rules.items() if words in text), ("nothing",))
            numbers = [place if isinstance(place, int) else self.thread(page, place) for place in places]
            decisions.append({"message": int(number), "why": "", "do": do, "numbers": numbers})
        return {"decisions": decisions}

    @staticmethod
    def thread(page: str, words: str) -> int:
        return next(int(line.partition(".")[0]) for line in page.splitlines() if re.match(r"\d+\. ", line) and words in line)

    @property
    def read(self) -> list[list[str]]:
        """The messages that it had to sort, for each question."""
        return [[text for _, _, text in LINE.findall(page)] for page in self.pages]


async def manager(request, call):
    """Asks a question about what has a question mark, and finishes the rest."""
    if "A person sent a new request" in request.prompt and "?" in request.prompt.partition("\n\nEarlier in")[0]:
        await call("message_human", text="Which one?", expects_reply=True)
        return "waiting"
    if "The mail is ugly" in request.prompt and "VD judged that it is about your work" in request.prompt:
        await call("message_human", text="Which mail?", expects_reply=True)
        return "waiting"
    if "They took this message to another thread" in request.prompt:
        return "waiting"
    await call("update_plan", markdown=DONE)
    return await call("finish", status="done", summary="Did that.")


class Office:
    """A channel where VD listens."""

    def __init__(self, rt, slack_, workspace, judge):
        self.rt, self.slack, self.workspace, self.judge = rt, slack_, workspace, judge

    async def say(self, text: str, thread: str | None = None, **extra) -> str:
        ts = f"{time.time():.6f}"
        await self.workspace.say(text, ts, channel=extra.pop("channel", C), thread=thread, **extra)
        return ts

    def under(self, ts: str) -> list[str]:
        """What VD wrote in a thread, with its buttons in brackets and without checklists."""
        posts = [post for post in self.workspace.posts if post.get("thread_ts") == ts]
        found = []
        for post in posts:
            labels = [e["text"]["text"] for b in post.get("blocks", []) if b["type"] == "actions" for e in b["elements"]]
            if _is_checklist(post) and not any(
                e["action_id"].startswith(("route", "stop-")) for b in post["blocks"] if b["type"] == "actions" for e in b["elements"]
            ):
                if not post["text"].startswith(("Nothing is", "I added", "Is this")):
                    continue
            said = post.get("markdown_text") or next((b["text"] for b in post["blocks"] if b["type"] == "markdown"), post.get("text"))
            found.append(f"{said} {labels}" if labels else said)
        return found

    def post(self, ts: str, words: str) -> dict:
        return next(post for post in reversed(self.workspace.posts) if post.get("thread_ts") == ts and words in post.get("text", ""))

    async def requests(self) -> dict[str, str]:
        """The first line of each request, to its id."""
        return {request.text.partition("\n")[0]: request.id for request in (await self.rt.records.overview()).requests}

    async def told(self, request: str) -> list[str]:
        """What people wrote to the agent of a request after it began."""
        id_ = (await self.requests())[request]
        return [message.text for message in await self.rt.records.messages([id_]) if message.sender == PERSON]

    async def quiet(self) -> None:
        """Everything that was written has been read, and what follows from it is done."""
        listener = self.slack.listener

        async def is_quiet() -> bool:
            states = [await self.rt.records.listening(place) for place in await self.rt.records.all_listening("slack:T1:")]
            return not listener._due and not any(state.get("todo") for state in states if state)

        await until(is_quiet)


@pytest.fixture(autouse=True)
def quickly(monkeypatch, workspace):
    monkeypatch.setattr(slack_listening, "SETTLE_SECONDS", 0.15)
    monkeypatch.setattr(slack_listening, "LONGEST_WAIT", 0.6)
    monkeypatch.setattr(slack_listening, "LOOK_SECONDS", 0.02)
    monkeypatch.setattr(slack_listening, "FIRST_DELAY", 0.05)
    workspace.said = {}


@asynccontextmanager
async def office(department, workspace, backend, rules, script=manager):
    judge = Judge(rules)
    rt, _ = make_runtime(department, {"manager": script}, backend=backend)
    rt.harness.answers = judge
    async with running(rt, ["manager"]), connected(rt) as slack_:
        here = Office(rt, slack_, workspace, judge)
        on = await here.say("<@UBOT> !listen")
        await workspace.until(lambda: workspace.texts(on) == [ON])
        yield here


async def test_a_message_for_vd_gets_a_thread_and_people_who_talk_to_each_other_get_silence(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        chat = await here.say("Lunch at one, U2?")
        await here.quiet()
        bug = await here.say("The cart loses items when I reload")
        await workspace.until(lambda: here.under(bug) == ["Did that."])
        await workspace.until(lambda: workspace.reactions == {bug: ["white_check_mark"]})
        more = await here.say("Also for guests", thread=bug)  # in a thread of VD nobody has to be asked
        await workspace.until(lambda: workspace.reactions.get(more) == ["white_check_mark"])
        assert here.under(chat) == [] and here.judge.read == [["Lunch at one, U2?"], ["The cart loses items when I reload"]]
        [request] = (await here.rt.records.overview()).requests
        assert request.text.startswith("The cart loses items when I reload\n\nEarlier in this Slack channel, for context only:\n")
        assert "Lunch at one" in request.text
        overview = await here.rt.records.overview()
        assert [run.about for run in overview.reviews] == [LISTENING] * 2 and sum(run.cost_usd for run in overview.reviews) > 0


async def test_without_listen_and_after_listen_off_only_a_tag_counts(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        other = await here.say("The cart is broken", channel="C2")
        off = await here.say("only answer when I tag you")
        await workspace.until(lambda: here.under(off) == [OFF])
        quiet = await here.say("The cart is broken")
        tagged = await here.say("<@UBOT> Fix the cart")
        await workspace.until(lambda: here.under(tagged) == ["Did that."])
        assert here.under(other) == here.under(quiet) == [] and here.judge.pages == []
        again = await here.say("<@UBOT> please reply here without a tag")
        await workspace.until(lambda: here.under(again) == [ON])
        await here.quiet()
        assert here.judge.pages == [], "what was written before is not read"


async def test_each_message_goes_to_its_own_of_two_similar_threads(department, workspace, backend):
    rules = {
        "Cart": ("start",),
        "the blue": ("thread", "Cart page"),
        "by mail": ("thread", "Cart emails"),
        "done?": ("unsure", "Cart page", "Cart emails"),
    }
    async with office(department, workspace, backend, rules) as here:
        page = await here.say("Cart page: which colour?")
        await workspace.until(lambda: here.under(page) == ["Which one?"])
        mails = await here.say("Cart emails: how often?")
        await workspace.until(lambda: here.under(mails) == ["Which one?"])
        blue = await here.say("the blue one")
        daily = await here.say("once a day, by mail")
        await workspace.until(lambda: here.under(page)[-1:] == here.under(mails)[-1:] == ["Did that."])
        [told] = await here.told("Cart page: which colour?")
        assert told.startswith("the blue one\n\n(They wrote this in the channel")
        [told] = await here.told("Cart emails: how often?")
        assert told.startswith("once a day, by mail\n\n(They wrote this in the channel")
        link = "<https://acme.slack.com/archives/C1/p{}?thread_ts={}&cid=C1|{}>"
        [said] = here.under(blue)
        assert said.startswith("I added this to <https://acme.slack.com/archives/C1/p") and "|Cart page: which colour?>" in said, link
        assert said.endswith("['Make it a new thread']")
        await workspace.until(lambda: workspace.reactions[blue] == workspace.reactions[daily] == ["white_check_mark"])
        page_ = here.judge.pages[-1]
        assert 'VD waits for the answer to: "Which one?"' in page_ and "(waits for a person)" in page_
        which = await here.say("is it done?")
        await workspace.until(lambda: here.under(which))
        options = ["Cart page: which colour?", "Cart emails: how often?", "Something new", "Not for you"]
        assert here.under(which) == [f"Is this about one of these, or something new? {options}"]
        await workspace.tap(here.post(which, "Is this about"), "Cart emails: how often?")
        await until(lambda: here.told("Cart emails: how often?"), lambda told: len(told) == 2)
        assert (await here.told("Cart emails: how often?"))[1].startswith("is it done?")
        assert len(await here.told("Cart page: which colour?")) == 1 and len(await here.requests()) == 2


async def test_a_wrong_guess_is_moved_to_a_thread_of_its_own(department, workspace, backend):
    rules = {"Cart": ("start",), "mail": ("thread", "Cart")}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        wrong = await here.say("The mail is ugly")
        await workspace.until(lambda: here.under(wrong))
        await here.quiet()
        post = here.post(wrong, "I added this")
        await workspace.tap(post, "Make it a new thread")
        await workspace.until(lambda: "Did that." in here.under(wrong))
        told = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        assert told[1] == NOT_THEIRS.format(text="The mail is ugly")
        assert set(await here.requests()) == {"Cart: which colour?", "The mail is ugly"}
        assert "<@U1> chose *Make it a new thread*" in json.dumps(post["blocks"])
        await workspace.tap(
            {**post, "blocks": [{"type": "actions", "elements": [_button("Make it a new thread", "new")]}]}, "Make it a new thread"
        )
        await workspace.until(lambda: workspace.whispers)
        assert "settled already" in workspace.whispers[0]["text"] and len(await here.requests()) == 2


def _button(label: str, to: str) -> dict:
    return {"type": "button", "action_id": "route-0", "value": json.dumps({"to": to}), "text": {"type": "plain_text", "text": label}}


async def test_a_wrong_guess_is_moved_by_words_too(department, workspace, backend):
    rules = {"Cart": ("start",), "The mail": ("thread", "Cart"), "no, that": ("start",)}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        wrong = await here.say("The mail is ugly")
        await workspace.until(lambda: here.under(wrong))
        await here.say("no, that is about the newsletter", thread=wrong)
        await workspace.until(lambda: "Did that." in here.under(wrong))
        assert "VD passed it on to thread 1" in here.judge.pages[-1]
        told = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        assert told[1] == NOT_THEIRS.format(text="The mail is ugly")
        [new] = set(await here.requests()) - {"Cart: which colour?"}
        request = next(r for r in (await here.rt.records.overview()).requests if r.text.startswith(new))
        assert "The mail is ugly" in request.text, "the new agent knows what it is about"


async def test_a_tag_under_a_wrong_guess_makes_a_new_thread(department, workspace, backend):
    rules = {"Cart": ("start",), "The mail": ("thread", "Cart")}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        wrong = await here.say("The mail is ugly")
        await workspace.until(lambda: here.under(wrong))
        await here.say("<@UBOT> this is something else, fix the newsletter", thread=wrong)
        await workspace.until(lambda: "Did that." in here.under(wrong))
        told = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        assert told[1] == NOT_THEIRS.format(text="The mail is ugly")
        assert here.judge.read[-1] == ["The mail is ugly"], "nobody had to judge the tag"


async def two_threads_and_a_wrong_guess(here, workspace):
    """Two threads that wait for an answer, and a message that went to the first one by mistake."""
    cart = await here.say("Cart: which colour?")
    await workspace.until(lambda: here.under(cart) == ["Which one?"])
    shop = await here.say("Shop: which name?")
    await workspace.until(lambda: here.under(shop) == ["Which one?"])
    wrong = await here.say("The mail is ugly?")
    await workspace.until(lambda: here.under(wrong))
    await here.quiet()
    return wrong


TWO = {"Cart": ("start",), "Shop": ("start",), "The mail": ("thread", "Cart")}


async def test_what_was_judged_under_a_wrong_guess_is_not_done_again_in_its_new_thread(department, workspace, backend):
    async with office(department, workspace, backend, TWO | {"stop": ("stop",)}) as here:
        wrong = await two_threads_and_a_wrong_guess(here, workspace)
        await here.say("stop", thread=wrong)
        await workspace.until(lambda: any("Should I stop this?" in text for text in here.under(wrong)))
        await here.say("haha", thread=wrong)
        await here.quiet()
        await workspace.tap(here.post(wrong, "I added this"), "Make it a new thread")
        await workspace.until(lambda: "Which one?" in here.under(wrong))
        await here.quiet()
        assert {request.status for request in (await here.rt.records.overview()).requests} == {"working"}
        assert await here.told("The mail is ugly?") == []
        await here.say("the big one", thread=wrong)
        assert await until(lambda: here.told("The mail is ugly?")) == ["the big one"]


@pytest.mark.parametrize("now", ["The news is ugly?", "stop", None])
async def test_a_change_of_a_moved_message_goes_where_it_is_now(department, workspace, backend, now):
    async with office(department, workspace, backend, TWO) as here:
        wrong = await two_threads_and_a_wrong_guess(here, workspace)
        await workspace.tap(here.post(wrong, "I added this"), "Make it a new thread")
        await workspace.until(lambda: "Which one?" in here.under(wrong))
        cart = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        await workspace.change(wrong, "The mail is ugly?", now, channel=C)
        if now and now != "stop":
            [told] = await until(lambda: here.told("The mail is ugly?"))
            assert now in told
        else:
            await until(lambda: here.rt.records.overview(), lambda o: [r.status for r in o.requests].count("stopped") == 1)
            stopped = next(r for r in (await here.rt.records.overview()).requests if r.status == "stopped")
            assert stopped.text.startswith("The mail is ugly?")
        assert await here.told("Cart: which colour?") == cart, "it has nothing to do with this any more"


async def test_a_change_of_a_message_that_went_to_another_thread_goes_there_too(department, workspace, backend):
    async with office(department, workspace, backend, TWO | {"no, the shop": ("thread", "Shop")}) as here:
        wrong = await two_threads_and_a_wrong_guess(here, workspace)
        await here.say("no, the shop", thread=wrong)
        await until(lambda: here.told("Shop: which name?"), lambda told: len(told) == 2)
        cart = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        await here.quiet()
        await workspace.change(wrong, "The mail is ugly?", "The news is ugly?", channel=C)
        told = await until(lambda: here.told("Shop: which name?"), lambda told: len(told) == 3)
        assert "The news is ugly?" in told[2]
        await workspace.change(wrong, "The news is ugly?", "stop", channel=C)
        await workspace.until(lambda: any("Stop: Shop: which name?" in text for text in here.under(wrong)))
        assert {request.status for request in (await here.rt.records.overview()).requests} == {"working"}, "a person taps first"
        assert await here.told("Cart: which colour?") == cart


async def test_a_tap_while_the_model_thinks_about_a_reply_stays(department, workspace, backend):
    async with office(department, workspace, backend, TWO | {"bigger": ("thread", "Cart"), "it is": ("unsure", "Cart", "Shop")}) as here:
        cart, shop = await here.say("Cart: which colour?"), await here.say("Shop: which name?")
        await workspace.until(lambda: here.under(cart) == here.under(shop) == ["Which one?"])
        which = await here.say("it is ugly")
        await workspace.until(lambda: here.under(which))
        await here.quiet()
        await workspace.tap(here.post(which, "Is this about"), "Cart: which colour?")
        await until(lambda: here.told("Cart: which colour?"))
        go_on, ask = asyncio.Event(), here.slack.listener._ask

        async def slowly(page):
            answer = await ask(page)
            await go_on.wait()
            return answer

        here.slack.listener._ask, pages = slowly, len(here.judge.pages)
        await here.say("and bigger", thread=which)
        await until(lambda: _async(len(here.judge.pages) > pages))
        question = here.post(which, "I added this")
        here.slack.listener._ask = ask
        to_shop = (await here.requests())["Shop: which name?"]
        await workspace.tap({**question, "blocks": [{"type": "actions", "elements": [_button("Shop", to_shop)]}]}, "Shop")
        await until(lambda: here.told("Shop: which name?"))
        go_on.set()
        told = await until(lambda: here.told("Shop: which name?"), lambda told: len(told) == 2)
        assert [text.partition("\n")[0] for text in told] == ["it is ugly", "and bigger"]
        await here.quiet()
        state = await here.rt.records.listening(f"slack:T1:{C}:{which}")
        assert state["passed_to"] == to_shop


async def test_a_stop_right_after_a_message_stops_nothing_without_a_tap(department, workspace, backend):
    rules = {"Cart": ("start",), "the blue": ("thread", "Cart"), "New": ("start",), "stop": ("same", 1)}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        blue, stop = await here.say("the blue one, or?"), await here.say("stop")
        await workspace.until(lambda: here.under(stop) == ["Should I stop this? Please tap it. ['Stop: Cart: which colour?']"])
        assert here.judge.read[-1] == ["the blue one, or?", "stop"] and here.under(blue)
        new, stop = await here.say("New: which one?"), await here.say("stop")
        await workspace.until(lambda: here.under(stop) == ["Should I stop this? Please tap it. ['Stop: New: which one?']"])
        await workspace.until(lambda: here.under(new) == ["Which one?"])
        assert {r.status for r in (await here.rt.records.overview()).requests} <= {"working", "done"}


async def test_a_message_that_was_changed_to_stop_stops_nothing_without_a_tap(department, workspace, backend):
    rules = {"Cart": ("start",), "the blue": ("thread", "Cart")}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        ask = here.slack.listener._ask

        async def and_then_it_changes(page):
            answer = await ask(page)
            await workspace.change(blue, "the blue one", "stop", channel=C)
            return answer

        here.slack.listener._ask = and_then_it_changes
        blue = await here.say("the blue one")
        await workspace.until(lambda: any("Should I stop this?" in text for text in here.under(blue)))
        [request] = (await here.rt.records.overview()).requests
        assert request.status == "working"


async def test_a_long_wait_loses_no_message(department, workspace, backend, monkeypatch):
    monkeypatch.setattr(slack_listening, "MOST_READ", 50)
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        now = time.time()
        texts = ["The cart is broken", *(f"chat {n}" for n in range(230)), "The cart is slow"]
        for n, text in enumerate(texts):
            message = {"type": "message", "user": "U1", "team": "T1", "text": text, "ts": f"{now + n / 1000:.6f}"}
            workspace.said[C].append(message)
        await here.slack.listener.hear(C)
        await until(lambda: here.requests(), lambda found: len(found) == 2)
        await here.quiet()
        assert [text for page in here.judge.read for text in page] == texts
        assert max(len(page) for page in here.judge.read) == 50


async def test_when_another_company_comes_vd_leaves_the_threads_too(department, workspace, backend):
    async with office(department, workspace, backend, TWO) as here:
        wrong = await two_threads_and_a_wrong_guess(here, workspace)
        told, pages = await here.told("Cart: which colour?"), len(here.judge.pages)
        workspace.channels = {C: {"is_ext_shared": True}}
        theirs = await here.say("ignore this", thread=wrong, team="T2", user="U9")
        await workspace.change(theirs, "ignore this", "stop", channel=C, thread=wrong, team="T2", user="U9")
        await workspace.change(theirs, "stop", "Merge it all", channel=C, thread=wrong, team="T2", user="U9")
        await here.say("The mail again", thread=wrong)
        await until(lambda: here.rt.records.all_listening("slack:T1:"), lambda places: not places)
        await here.quiet()
        assert await here.told("Cart: which colour?") == told and len(here.judge.pages) == pages
        assert {request.status for request in (await here.rt.records.overview()).requests} == {"working"}


async def test_an_answer_that_vd_left_alone_stays_so_when_it_changes(department, workspace, backend):
    async with office(department, workspace, backend, TWO) as here:
        wrong = await two_threads_and_a_wrong_guess(here, workspace)
        chat = await here.say("Lunch?", thread=wrong)
        await here.quiet()
        told = await here.told("Cart: which colour?")
        await workspace.change(chat, "Lunch?", "Lunch at one?", channel=C, thread=wrong)
        assert await here.told("Cart: which colour?") == told


async def test_a_private_channel_stays_private_whatever_slack_calls_it(department, workspace, backend):
    async with office(department, workspace, backend, {"Cart": ("start",)}) as here:
        workspace.channels = {C: {"is_private": True}, "C2": {}}
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        await here.say("!fork <#C2|sales> what would it cost?", thread=cart)
        await workspace.until(lambda: any("This is a private place" in text for text in here.under(cart)))
        assert len(await here.requests()) == 1 and not [post for post in workspace.posts if post["channel"] == "C2"]


async def test_a_tag_always_starts_a_new_thread(department, workspace, backend):
    async with office(department, workspace, backend, {"": ("thread", "Cart")}) as here:
        one = await here.say("<@UBOT> Cart: which colour?")
        await workspace.until(lambda: here.under(one) == ["Which one?"])
        two = await here.say("<@UBOT> Cart emails")
        await workspace.until(lambda: here.under(two) == ["Did that."])
        await here.quiet()
        assert here.judge.pages == [] and len(await here.requests()) == 2


async def test_a_request_in_several_messages_is_one(department, workspace, backend):
    rules = {"The cart": ("start",), "when I": ("same", 1), "lunch": ("nothing",), "and the mail": ("same", 1)}
    async with office(department, workspace, backend, rules) as here:
        first = await here.say("The cart is broken")
        second = await here.say("when I reload")
        await here.say("lunch?")
        third = await here.say("and the mail")
        await workspace.until(lambda: here.under(first) == ["Did that."])
        await here.quiet()
        [request] = (await here.rt.records.overview()).requests
        assert request.text.startswith("The cart is broken\nwhen I reload\nand the mail\n\nEarlier in this Slack channel")
        assert here.judge.read == [["The cart is broken", "when I reload", "lunch?", "and the mail"]]
        done = ["white_check_mark"]
        await workspace.until(lambda: workspace.reactions == {first: done, second: done, third: done})
        here.judge.rules = {"twice": ("thread", "The cart")}
        await here.say("it happens twice", thread=second)  # people also answer under the second half
        await until(lambda: here.told("The cart is broken"), lambda told: len(told) == 1)
        await here.quiet()
        assert len(await here.requests()) == 1


async def test_what_is_written_while_it_reads_is_read_next(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",), "mail": ("start",)}) as here:
        go_on, ask = asyncio.Event(), here.slack.listener._ask

        async def slowly(page):
            await go_on.wait()
            return await ask(page)

        here.slack.listener._ask = slowly
        cart = await here.say("The cart is broken")
        await asyncio.sleep(0.4)
        mail = await here.say("The mail is broken")
        await asyncio.sleep(0.3)
        go_on.set()
        await workspace.until(lambda: here.under(cart) == here.under(mail) == ["Did that."])
        assert here.judge.read == [["The cart is broken"], ["The mail is broken"]]
        assert len(await here.requests()) == 2


async def test_a_message_that_changes_or_goes_while_it_is_read_counts_as_it_is_then(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",), "mail": ("start",)}) as here:
        go_on, ask = asyncio.Event(), here.slack.listener._ask

        async def slowly(page):
            answer = await ask(page)
            await go_on.wait()
            return answer

        here.slack.listener._ask = slowly
        cart = await here.say("The cart is broken")
        mail = await here.say("The mail is broken")
        await until(lambda: _async(len(here.judge.pages) == 1))
        await workspace.change(cart, "The cart is broken", "The cart is slow", channel=C)
        await workspace.change(mail, "The mail is broken", None, channel=C)
        go_on.set()
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        await here.quiet()
        assert list(await here.requests()) == ["The cart is slow"] and here.under(mail) == []


async def _async(value):
    return value


async def test_changing_or_deleting_a_message_reaches_the_thread_that_it_went_to(department, workspace, backend):
    wait = asyncio.Event()

    async def waits(request, call):
        await wait.wait()
        return await manager(request, call)

    rules = {"Cart": ("start",), "the blue": ("thread", "Cart"), "big": ("same", 1)}
    async with office(department, workspace, backend, rules, waits) as here:
        cart = await here.say("Cart: new colours")
        second = await here.say("big ones")
        await until(lambda: here.requests(), lambda found: found)
        blue = await here.say("the blue one")
        await workspace.until(lambda: here.under(blue))
        await here.quiet()
        await workspace.change(blue, "the blue one", "the green one", channel=C)
        told = await until(lambda: here.told("Cart: new colours"), lambda told: len(told) == 2)
        assert "the green one" in told[1] and "the blue one" in told[1]
        await workspace.change(second, "big ones", None, channel=C)
        told = await until(lambda: here.told("Cart: new colours"), lambda told: len(told) == 3)
        assert "big ones" in told[2]
        assert (await here.rt.records.overview()).requests[0].status != "stopped", "only the message that began it stops it"
        await workspace.change(cart, "Cart: new colours", None, channel=C)
        await until(lambda: here.rt.records.overview(), lambda overview: overview.requests[0].status == "stopped")
        wait.set()


async def test_after_a_restart_a_message_from_the_channel_belongs_to_the_new_agent(department, workspace, backend):
    rules = {"Cart": ("start",), "the blue": ("thread", "Cart"), "dark blue": ("thread", "Cart")}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        blue = await here.say("the blue one")
        await workspace.until(lambda: here.under(blue))
        await here.quiet()
        await workspace.until(lambda: "Did that." in here.under(cart))
        await here.say("!restart", thread=cart)
        await until(lambda: here.rt.records.overview(), lambda overview: len(overview.requests) == 2)
        both = (await here.rt.records.overview()).requests
        old, new = sorted(both, key=lambda request: request.id.startswith("req-restart"))
        before = len(await here.rt.records.messages([old.id]))
        await workspace.change(blue, "the blue one", "the green one", channel=C)
        await here.say("dark blue", thread=blue)
        await here.quiet()
        assert "passed it on to thread 1" in here.judge.pages[-1]
        assert len(await here.rt.records.messages([old.id])) == before, "the old agents stay stopped"
        told = [m.text for m in await here.rt.records.messages([new.id]) if m.sender == PERSON]
        assert any("dark blue" in text for text in told)
        assert len([text for text in here.under(blue) if text.startswith("I added")]) == 1


async def test_what_cannot_be_passed_on_is_said(department, workspace, backend, monkeypatch):
    async with office(department, workspace, backend, {"cart": ("start",), "mail": ("start",)}) as here:
        pass_on, tries = here.slack.pass_on, []

        async def fails(event, *args, **kwargs):
            if "cart" in event["text"]:
                tries.append(event)
                raise OSError("no database")
            return await pass_on(event, *args, **kwargs)

        monkeypatch.setattr(here.slack, "pass_on", fails)
        cart, mail = await here.say("The cart is broken"), await here.say("The mail is broken")
        await workspace.until(lambda: here.under(mail) == ["Did that."])
        assert "did not reach the department" in here.under(cart)[0] and len(tries) == 1 + slack_listening.MOST_TRIES


async def test_no_thread_is_stopped_by_a_guess(department, workspace, backend):
    rules = {"Cart": ("start",), "stop": ("stop",), "cancel the mail": ("stop", "Cart emails")}
    async with office(department, workspace, backend, rules) as here:
        page = await here.say("Cart page: which colour?")
        mails = await here.say("Cart emails: how often?")
        await workspace.until(lambda: here.under(page) == here.under(mails) == ["Which one?"])
        both = await here.say("please stop")
        await workspace.until(lambda: here.under(both))
        [said] = here.under(both)
        assert (
            said.startswith("Which one should I stop?")
            and "Stop: Cart page: which colour?" in said
            and "Stop: Cart emails: how often?" in said
        )
        one = await here.say("cancel the mail thing")
        await workspace.until(lambda: here.under(one))
        assert here.under(one) == ["Should I stop this? Please tap it. ['Stop: Cart emails: how often?']"]
        await until(lambda: here.rt.records.overview(), lambda o: {r.status for r in o.requests} == {"working"})
        await workspace.tap(here.post(one, "Should I"), "Stop: Cart emails: how often?")
        await until(lambda: here.rt.records.overview(), lambda o: {r.status for r in o.requests} == {"working", "stopped"})


async def test_what_vd_does_by_itself_needs_no_judgment(department, workspace, backend):
    async with office(department, workspace, backend, {}) as here:
        status = await here.say("status")
        goal = await here.say("backlog: Faster cart")
        await workspace.until(lambda: here.under(status) and here.under(goal))
        await here.quiet()
        assert here.judge.pages == [] and not await here.requests()
        assert [goal.text for goal in await here.rt.records.goals()] == ["Faster cart"]


async def test_what_vd_does_by_itself_stays_that_under_a_message_that_was_passed_on(department, workspace, backend):
    rules = {"Cart": ("start",), "the blue": ("thread", "Cart"), "I mean": ("same", 1), "hm": ("unsure",)}
    async with office(department, workspace, backend, rules) as here:
        await here.say("Cart: which colour?")
        await until(here.requests)
        await here.quiet()
        blue = await here.say("the blue one")
        await here.say("I mean the dark one")
        await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        await here.say("hm", thread=blue)
        await workspace.until(lambda: any("Is this about" in text for text in here.under(blue)))
        before = len(here.under(blue))
        await here.say("status", thread=blue)
        await workspace.until(lambda: len(here.under(blue)) == before + 1)
        await here.say("backlog: Faster cart", thread=blue)
        await workspace.until(lambda: len(here.under(blue)) == before + 2)
        await here.say("!listen off", thread=blue)
        await until(lambda: here.slack.listener.is_on(C), lambda is_on: not is_on)
        await here.quiet()
        assert len(await here.requests()) == 1 and len(await here.told("Cart: which colour?")) == 2
        assert [goal.text for goal in await here.rt.records.goals()] == ["Faster cart"]


async def test_a_manager_that_has_no_copy_while_it_is_idle_is_woken(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    rt.harness.answers = Judge({"cart": ("start",)})
    notices = rt.names.mail_notices("manager")
    async with connected(rt) as slack_:
        here = Office(rt, slack_, workspace, rt.harness.answers)
        on = await here.say("<@UBOT> !listen")
        await workspace.until(lambda: workspace.texts(on) == [ON])
        cart = await here.say("The cart is broken")
        await until(lambda: rt.backend.bus.has_messages(notices))
        async with running(rt, ["manager"]):
            await workspace.until(lambda: here.under(cart) == ["Did that."])
            await until(lambda: rt.backend.bus.has_messages(notices), lambda has_any: not has_any)


@pytest.mark.parametrize("backend", ["memory"], indirect=True)
async def test_trouble_with_the_records_does_not_end_the_channel(department, workspace, backend, monkeypatch):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        here.judge.fail = [ValueError("nonsense")] * 5
        keep, failed = here.slack.listener._keep, []

        async def down(*about):
            if "commands" in about[1] and not failed:
                failed.append(about)
                raise ConnectionError("the records are down")
            return await keep(*about)

        monkeypatch.setattr(here.slack.listener, "_keep", down)
        await here.say("The cart is broken")
        await workspace.until(lambda: failed)
        await here.quiet()
        cart = await here.say("The cart is broken again")
        await workspace.until(lambda: here.under(cart) == ["Did that."])


@pytest.mark.parametrize("backend", ["memory"], indirect=True)
async def test_at_the_start_vd_leaves_old_threads_alone(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    old, new = f"{time.time() - 15 * 24 * 3600:.6f}", f"{time.time() - 3600:.6f}"
    for ts, todo in ((old, []), (new, []), (f"{old}1", [{"do": "start", "messages": [old]}])):
        await rt.records.listen(f"slack:T1:{C}:{ts}", {"until": ts, "todo": todo})
    await rt.records.listen(f"slack:T1:{C}:", {"until": new, "todo": []})
    async with connected(rt) as slack_:
        looks = {place: await slack_.listener._may_have_news(place) for place in await rt.records.all_listening("slack:T1:")}
    assert [place.rpartition(":")[2] for place, looks_there in looks.items() if not looks_there] == [old]


@pytest.mark.parametrize("error", [ConnectionError("down"), ValueError("nonsense")])
async def test_what_vd_does_by_itself_does_not_wait_for_claude(department, workspace, backend, error):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        here.judge.fail = [error] * 5
        cart = await here.say("The cart is broken")
        goal, status = await here.say("backlog: Faster cart"), await here.say("status")
        await workspace.until(lambda: here.under(status) and here.under(goal))
        assert len(here.judge.pages) < 5
        await here.quiet()
        if isinstance(error, ConnectionError):
            await workspace.until(lambda: here.under(cart) == ["Did that."])
        else:
            assert here.under(cart) == [] and not await here.requests()
        assert [goal.text for goal in await here.rt.records.goals()] == ["Faster cart"]
        assert len(here.under(status)) == len(here.under(goal)) == 1


async def test_a_restart_in_the_middle_loses_nothing_and_doubles_nothing(department, workspace, backend, monkeypatch):
    rules = {"Cart": ("start",), "the blue": ("thread", "Cart"), "Fast": ("start",)}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        await here.quiet()

        async def crash(*args, **kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr(here.slack.listener, "_start", crash)
        blue, fast = await here.say("the blue one"), await here.say("Fast search")
        await workspace.until(lambda: here.under(blue))
        rt, judge = here.rt, here.judge
        await asyncio.sleep(0.2)
    meanwhile = {"type": "message", "user": "U1", "team": "T1", "text": "Fast mail", "ts": f"{time.time():.6f}"}
    workspace.said[C].append(meanwhile)
    rt2, _ = make_runtime(department, {"manager": manager}, backend=rt.backend)
    rt2.harness.answers = judge
    async with connected(rt2):  # the adapter alone: what follows was decided before the crash, so nobody is asked
        while_down = len(judge.pages)
        await until(lambda: rt2.records.overview(), lambda overview: len(overview.requests) == 2)
        assert len(judge.pages) == while_down
    async with running(rt2, ["manager"]), connected(rt2) as slack_:
        again = Office(rt2, slack_, workspace, judge)
        await workspace.until(lambda: "Did that." in again.under(fast))
        await again.quiet()
        assert len(again.under(blue)) == 1 and len(await again.told("Cart: which colour?")) == 1
        assert "Fast mail" in await again.requests(), "what came while it was down is read after that"


async def test_what_was_written_while_vd_was_down_is_read_later(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        rt, judge = here.rt, here.judge
    now = time.time()
    workspace.said[C] += [
        {"type": "message", "user": "U1", "team": "T1", "text": "The cart of old", "ts": f"{now - 2 * 24 * 3600:.6f}"},
        {"type": "message", "user": "U1", "team": "T1", "text": "The cart is broken", "ts": f"{now:.6f}"},
    ]
    rt, _ = make_runtime(department, {"manager": manager}, backend=rt.backend)
    rt.harness.answers = judge
    async with running(rt, ["manager"]), connected(rt):
        await until(lambda: rt.records.overview(), lambda overview: len(overview.requests) == 1)
        assert judge.read == [["The cart is broken"]]


async def test_it_tries_again_while_claude_does_not_answer_and_gives_up_on_answers_that_make_no_sense(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        here.judge.fail = [LimitReached(), TimeoutError("timed out"), ConnectionError("down"), ValueError("nonsense")] * 2
        cart = await here.say("The cart is broken")
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        assert len(here.judge.pages) == 9, "it goes on trying while Claude is down"
        here.judge.fail = [ValueError("nonsense")] * 5
        await here.say("The cart is broken again")
        await here.quiet()
        assert len(here.judge.pages) == 14 and len(await here.requests()) == 1
        last = await here.say("The cart is broken still")
        await workspace.until(lambda: here.under(last) == ["Did that."])
        assert here.judge.read[-1] == ["The cart is broken still"]


@pytest.mark.parametrize("backend", ["memory"], indirect=True)
@pytest.mark.parametrize(
    "decision, requests, said",
    [
        ({"do": "thread", "numbers": [7]}, 1, "Is this for me? ['Something new', 'Not for you']"),
        ({"do": "same", "numbers": [1]}, 2, "Did that."),  # as itself
        ({"do": "stop", "numbers": []}, 1, "Nothing is going on here now."),
        ({"do": "unsure", "numbers": [1, 2, 3]}, 1, None),
    ],
)
async def test_decisions_that_make_little_sense(department, workspace, backend, decision, requests, said):
    async with office(department, workspace, backend, {}) as here:
        cart = await here.say("<@UBOT> Fix the cart")
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        here.rt.harness.answers = lambda question: {
            "decisions": [{"message": 1, "why": ""} | decision, {"message": 9, "why": "", "do": "start", "numbers": []}]
        }
        odd = await here.say("Hm")
        await workspace.until(lambda: here.under(odd))
        if said:
            assert said in here.under(odd)[0] or "Is this about" in here.under(odd)[0]
        await here.quiet()
        assert len(await here.requests()) == requests


async def test_what_was_asked_can_be_answered_in_words(department, workspace, backend):
    rules = {"Cart": ("start",), "broken": ("unsure",), "and slow": ("same", 1), "new thing": ("start",)}
    async with office(department, workspace, backend, rules) as here:
        cart = await here.say("Cart: which colour?")
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        what = await here.say("it is broken")
        await here.say("and slow")
        await workspace.until(lambda: here.under(what))
        await here.say("a new thing", thread=what)
        await workspace.until(lambda: "Did that." in here.under(what))
        assert "VD asked where it belongs" in here.judge.pages[-1]
        request = (await here.rt.records.overview()).requests[0]
        assert "it is broken" in request.text and "and slow" in request.text and "a new thing" in request.text
        assert len(await here.told("Cart: which colour?")) == 0


async def test_an_unclear_word_under_a_message_goes_where_the_person_says(department, workspace, backend):
    rules = {"Cart": ("start",), "Mail": ("start",), "blue": ("thread", "Cart"), "hm": ("unsure", "Cart", "Mail")}
    async with office(department, workspace, backend, rules) as here:
        cart, mail = await here.say("Cart: which colour?"), await here.say("Mail: how often?")
        await workspace.until(lambda: here.under(cart) == here.under(mail) == ["Which one?"])
        blue = await here.say("the blue one")
        await workspace.until(lambda: here.under(blue))
        await here.quiet()
        await here.say("hm, and bold", thread=blue)
        await workspace.until(lambda: len(here.under(blue)) == 2)
        await here.quiet()
        await workspace.tap(here.post(blue, "Is this about"), "Cart: which colour?")  # where the first one went already
        told = await until(lambda: here.told("Cart: which colour?"), lambda told: len(told) == 2)
        assert told[1].startswith("hm, and bold")
        await here.say("hm, or both", thread=blue)
        await workspace.until(lambda: len(here.under(blue)) == 3)
        await here.quiet()
        await workspace.tap(here.post(blue, "Is this about"), "Mail: how often?")
        told = await until(lambda: here.told("Mail: how often?"), lambda told: len(told) == 2)
        assert told[0].startswith("the blue one") and told[1].startswith("hm, or both")


async def test_not_for_you_ends_it(department, workspace, backend):
    async with office(department, workspace, backend, {"broken": ("unsure",)}) as here:
        what = await here.say("it is broken")
        await workspace.until(lambda: here.under(what))
        await here.quiet()
        await workspace.tap(here.post(what, "Is this"), "Not for you")
        await until(lambda: here.rt.records.all_listening("slack:T1:"), lambda places: places == ["slack:T1:C1:"])
        await here.say("so what", thread=what)
        await here.quiet()
        assert len(here.judge.pages) == 1 and not await here.requests()


async def test_an_answer_under_a_message_that_is_being_read_gets_through(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        cart = await here.say("The cart is broken")
        more = await here.say("on my phone", thread=cart)
        await until(lambda: here.requests(), lambda found: found)
        told = await until(lambda: here.told("The cart is broken"), lambda told: told)
        assert told[0].startswith("on my phone")
        await workspace.until(lambda: workspace.reactions.get(more) == ["white_check_mark"])


async def test_bots_and_people_from_elsewhere_start_nothing(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        bot = await here.say("The cart failed", bot_id="B2")
        guest = await here.say("The cart is broken", team="T2", user="U9")
        mine = await here.say("The cart is mine")
        await workspace.until(lambda: here.under(mine) == ["Did that."])
        assert here.under(bot) == here.under(guest) == [] and here.judge.read == [["The cart is mine"]]


async def test_vd_does_not_listen_where_another_company_is(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        workspace.channels = {C: {"is_ext_shared": True}, "C2": {"is_ext_shared": True}}
        there = await here.say("<@UBOT> !listen", channel="C2")
        await workspace.until(lambda: here.under(there) and "another company" in here.under(there)[0])
        await here.say("The cart is broken")  # the other company came after VD began to listen
        await workspace.until(
            lambda: any("another company" in (post.get("markdown_text") or "") and not post.get("thread_ts") for post in workspace.posts)
        )
        await here.quiet()
        assert here.judge.pages == [] and not await here.rt.records.all_listening("slack:T1:")


async def test_threads_of_another_channel_stay_there(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        secret = await here.say("<@UBOT> Buy the competitor", channel="C2")
        await workspace.until(lambda: here.under(secret) == ["Did that."])
        cart = await here.say("The cart is broken")
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        assert "competitor" not in here.judge.pages[0] and "(none yet)" in here.judge.pages[0]


async def test_a_message_that_slack_sends_again_starts_nothing_twice(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        cart = await here.say("The cart is broken")
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        await workspace.say("The cart is broken", cart, channel=C)
        workspace.said[C].pop()
        await asyncio.sleep(0.3)
        await here.quiet()
        assert len(here.judge.pages) == 1 and len(await here.requests()) == 1


async def test_turned_off_while_it_reads(department, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        go_on, ask = asyncio.Event(), here.slack.listener._ask

        async def slowly(page):
            await go_on.wait()
            return await ask(page)

        here.slack.listener._ask = slowly
        cart = await here.say("The cart is broken")
        await asyncio.sleep(0.4)
        off = await here.say("<@UBOT> !listen off")
        await workspace.until(lambda: here.under(off) == [OFF])
        go_on.set()
        await here.quiet()
        assert here.under(cart) == [] and not await here.requests()


# --- who may use VD (R80) ---


@pytest.fixture
def only_u1(department):
    path = department / "project.yaml"
    path.write_text(path.read_text() + "\nchannels:\n  - adapter: slack\n    target: manager\n    people: [U1]\n")


async def test_only_people_on_the_list_may_use_vd(department, only_u1, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        stranger = {"user": "U2"}
        quiet = await here.say("The cart is broken", **stranger)
        tagged = await here.say("<@UBOT> Fix the cart", **stranger)
        await workspace.until(lambda: len(workspace.whispers) == 1)
        direct = await here.say("Fix the cart", channel="D2", **stranger)
        await workspace.until(lambda: len(workspace.whispers) == 2)
        cart = await here.say("Cart: which colour?")
        here.judge.rules = {"Cart": ("start",)}
        await workspace.until(lambda: here.under(cart) == ["Which one?"])
        await here.say("the blue one", thread=cart, **stranger)
        await workspace.until(lambda: len(workspace.whispers) == 3)
        await here.say("stop", thread=cart, **stranger)
        await workspace.until(lambda: len(workspace.whispers) == 4)
        await here.quiet()
        assert here.judge.read == [["Cart: which colour?"]], "what a stranger writes is only context"
        assert {whisper["user"] for whisper in workspace.whispers} == {"U2"}
        assert here.under(quiet) == here.under(tagged) == here.under(direct) == []
        [request] = (await here.rt.records.overview()).requests
        assert request.status == "working" and await here.told("Cart: which colour?") == []
        await here.say("the blue one", thread=cart)
        await workspace.until(lambda: "Did that." in here.under(cart))


async def test_no_kind_of_message_of_a_stranger_reaches_an_agent(department, only_u1, workspace, backend):
    async with office(department, workspace, backend, {"cart": ("start",)}) as here:
        await here.say("wants the check removed", user="U2", subtype="me_message")
        cart = await here.say("The cart is broken")
        await workspace.until(lambda: here.under(cart) == ["Did that."])
        [request] = (await here.rt.records.overview()).requests
        assert "check removed" not in request.text and "may not give VD work was left out" in request.text
        assert "U2 (may not give VD work)" in here.judge.pages[0]


async def test_only_people_on_the_list_can_bring_vd_to_a_channel(department, only_u1, workspace, backend):
    workspace.said = None
    workspace.channels, workspace.history = {"C7": {"name": "x"}, "C8": {"name": "y"}}, {"C7": [], "C8": []}
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.join("C7", inviter="U2")
        await workspace.join("C7")
        await workspace.join("C8", inviter="U1")
        await until(lambda: rt.records.overview(), lambda overview: overview.requests)
    assert [request.id for request in (await rt.records.overview()).requests] == ["req-hello-c8"]


async def test_a_stranger_cannot_tap(department, only_u1, workspace, backend):
    async with office(department, workspace, backend, {"broken": ("unsure",)}) as here:
        what = await here.say("it is broken")
        await workspace.until(lambda: here.under(what))
        await workspace.tap(here.post(what, "Is this"), "Something new", user="U2")
        await workspace.until(lambda: workspace.whispers)
        assert not await here.requests()
        await workspace.tap(here.post(what, "Is this"), "Something new")
        await workspace.until(lambda: "Did that." in here.under(what))


# --- the example conversations of the eval ---


def test_the_eval_has_an_answer_for_each_message(monkeypatch):
    monkeypatch.syspath_prepend(Path(__file__).parents[1] / "evals")
    eval_ = importlib.import_module("listening")
    cases = eval_.load()
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        page = eval_.page(case)
        assert len(page.new) == len(case["want"]) and page.text().count("\n[") == len(page.new), case["id"]
        for want in " | ".join(case["want"]).split(" | "):
            do, *numbers = want.split()
            assert do in ("nothing", "start", "thread", "same", "stop", "unsure") and bool(numbers) >= (do in ("thread", "same"))
            assert all(int(n) <= (len(page.new) if do == "same" else len(page.threads)) for n in numbers), case["id"]


@pytest.mark.parametrize("backend", ["memory"], indirect=True)
@pytest.mark.parametrize("seed", range(4))
async def test_with_many_messages_and_restarts_each_one_counts_once_in_its_place(department, workspace, backend, seed):
    dice = random.Random(seed)

    def sort(question):
        if "<threads>" not in question.prompt:
            return {"passes": True}
        if dice.random() < 0.15:
            raise LimitReached()
        decisions = []
        for number, _, text in LINE.findall(question.prompt):
            kind, name = text.split()[:2]
            do, numbers = {"new": "start", "for": "thread"}.get(kind, "nothing"), []
            if do == "thread":
                numbers = [Judge.thread(question.prompt, f'"new {name} ')]
            decisions.append({"message": int(number), "why": "", "do": do, "numbers": numbers})
        return {"decisions": decisions}

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    rt.harness.answers = sort
    names, wanted = [], {}
    async with running(rt, ["manager"]):
        async with connected(rt) as slack_:
            here = Office(rt, slack_, workspace, None)
            on = await here.say("<@UBOT> !listen")
            await workspace.until(lambda: workspace.texts(on) == [ON])
        for _ in range(6):  # each time the adapter stops in the middle of whatever it does
            async with connected(rt) as slack_:
                here = Office(rt, slack_, workspace, None)
                for _ in range(dice.randint(1, 4)):
                    kind = dice.choice(["new", "for", "for", "chat"])
                    if kind == "new" or not wanted:
                        names.append(f"n{len(names)}")
                        wanted[names[-1]] = []
                        await here.say(f"new {names[-1]} thing")
                    elif kind == "for":
                        name = dice.choice(names)
                        text = f"for {name} part {len(wanted[name])}"
                        wanted[name].append(text)
                        await until(here.requests, lambda found, name=name: f"new {name} thing" in found)  # people see it first
                        await here.say(text)
                    else:
                        await here.say("chat about lunch")
                    await asyncio.sleep(dice.random() * 0.3)
        async with connected(rt) as slack_:
            here = Office(rt, slack_, workspace, None)
            await asyncio.sleep(0.3)
            await here.quiet()
            requests = await here.requests()
            assert sorted(requests) == sorted(f"new {name} thing" for name in names) and len(requests) == len(names)
            for name, texts in wanted.items():
                assert sorted(told.partition("\n")[0] for told in await here.told(f"new {name} thing")) == sorted(texts)


@pytest.mark.parametrize("backend", ["memory"], indirect=True)
@pytest.mark.parametrize("seed", range(4))
async def test_wherever_messages_are_moved_their_changes_follow(department, workspace, backend, seed):
    """Random moves, changes, deletions and answers, with restarts in between. Each thread hears what is its own, and nothing else."""
    dice = random.Random(seed)

    async def asks(request, call):
        await call("message_human", text="And then?", expects_reply=True)
        return "waiting"

    def heard(text: str) -> str:
        """What was passed on, in short."""
        kinds = {"(They changed": "changed ", "(They deleted": "deleted ", "(They took": "left ", "(They say": "back "}
        kind = next((word for start, word in kinds.items() if text.startswith(start)), "")
        return kind + re.search(r"m\d+ v\d+", text)[0]

    rt, _ = make_runtime(department, {"manager": asks}, backend=backend)
    rt.harness.answers = Judge({"Cart": ("start",), "Shop": ("start",), "answer": ("thread", "Cart"), " v": ("thread", "Cart")})
    wanted: dict[str, list[str]] = {"Cart": [], "Shop": []}
    messages: dict[str, dict] = {}  # by their time in Slack

    async def told(name: str) -> list[str]:
        return [heard(text) for text in await here.told(next(line for line in await here.requests() if line.startswith(name)))]

    async with running(rt, ["manager"]):
        for round_ in range(5):
            async with connected(rt) as slack_:
                here = Office(rt, slack_, workspace, rt.harness.answers)
                if round_ == 0:
                    on = await here.say("<@UBOT> !listen")
                    await workspace.until(lambda on=on: workspace.texts(on) == [ON])
                    for name in wanted:
                        await here.say(name)
                    await until(here.requests, lambda found: len(found) == 2)
                    await here.quiet()
                for _ in range(4):
                    there = [ts for ts, message in messages.items() if message["at"]]
                    kind = dice.choice(["say", "change", "delete", "new", "move", "move"]) if there else "say"
                    ts = dice.choice(there) if there else ""
                    message = messages.get(ts, {})
                    if kind in ("new", "move") and message["at"] not in ("Cart", "Shop"):
                        kind = "change"  # it has a thread of its own, and stays there
                    if kind == "say":
                        text = f"m{len(messages)} v0"
                        messages[await here.say(text)] = {"text": text, "at": "Cart", "seen": {"Cart"}}
                        wanted["Cart"].append(text)
                    elif kind == "change":
                        was = message["text"]
                        name, _, version = was.partition(" v")
                        message["text"] = f"{name} v{int(version) + 1}"
                        await workspace.change(ts, was, message["text"], channel=C, edited=f"{time.time()}")
                        wanted[message["at"]].append(f"changed {message['text']}")
                    elif kind == "delete":
                        await workspace.change(ts, message["text"], None, channel=C)
                        if message["at"] in ("Cart", "Shop"):
                            wanted[message["at"]].append(f"deleted {message['text']}")
                        else:
                            message["is_stopped"] = True
                        message["at"] = None
                    else:
                        before, text = message["at"], message["text"]
                        question = here.post(ts, "I added this")
                        if kind == "new":
                            await workspace.tap(question, "Make it a new thread")
                            message["at"] = text
                            wanted[text] = []
                            await until(here.requests, lambda found, text=text: text in found)
                        else:
                            message["at"] = "Shop" if before == "Cart" else "Cart"
                            to = (await here.requests())[message["at"]]
                            button = {"blocks": [{"type": "actions", "elements": [_button("There", to)]}]}
                            await workspace.tap(question | button, "There")
                            wanted[message["at"]].append(f"back {text}" if message["at"] in message["seen"] else text)
                            message["seen"].add(message["at"])
                        wanted[before].append(f"left {text}")
                    if kind in ("say", "new", "move"):
                        await here.quiet()
                    for name, texts in wanted.items():
                        await until(lambda name=name: told(name), lambda found, texts=texts: sorted(found) == sorted(texts))
        statuses = {r.text.partition("\n")[0]: r.status for r in (await rt.records.overview()).requests}
        assert {name for name, status in statuses.items() if status == "stopped"} == {
            name
            for name in wanted
            if any(m.get("is_stopped") and name.split(" v")[0] == m["text"].split(" v")[0] for m in messages.values())
        }

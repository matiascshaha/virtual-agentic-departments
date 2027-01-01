"""What VD does in a Slack thread besides talking: its checklist, reactions, Stop, questions with buttons, and files (R67 to R70)."""

# ruff: noqa: F811  the fixtures come from test_slack

from __future__ import annotations

import asyncio
import json
import os

import pytest
from conftest import make_runtime
from test_flow import running
from test_pull_requests import until
from test_slack import DONE, _is_checklist, backend, connected, workspace  # noqa: F401  two fixtures

from vdept.channels import slack, slack_files
from vdept.channels.terminal import new_request, send_request
from vdept.records.base import PERSON, Message

PLAN = "## Steps\n\n| # | Step | Status |\n| - | - | - |\n| 1 | Cart | {} |\n| 2 | Emails | to do |\n\n" + DONE
OLD_APP = "app_mentions:read,chat:write"


async def said(rt, text: str) -> list[Message]:
    [request] = (await rt.records.overview()).requests
    return [message for message in await rt.records.messages([request.id]) if text in message.text]


def everything(workspace) -> str:
    return "\n".join(str(post) for post in workspace.posts)


async def test_the_checklist_follows_the_work_and_the_reactions_follow_the_request(department, workspace, backend):
    go_on = asyncio.Event()

    async def manager(request, call):
        await call("update_plan", markdown=PLAN.format("working"))
        await go_on.wait()
        await call("mark_step", step=1, status="done")
        await call("mark_step", step=2, status="done")
        return await call("finish", status="done", summary="The shop works.")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.until(lambda: workspace.checklists("1.0") == ["*On it* in demo\n✱ *Cart*\n○ Emails"])
        assert workspace.reactions == {"1.0": ["eyes"]}
        go_on.set()
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"]})
    assert workspace.checklists("1.0") == ["*Done* in demo\n✓ Cart\n✓ Emails"], "one message, changed in place"
    assert workspace.texts("1.0") == ["The shop works."]
    assert not any(block["type"] == "actions" for block in workspace.posts[0]["blocks"]), "nothing to stop any more"
    assert "<@U1>" not in everything(workspace), "a result tags nobody"


async def test_a_follow_up_gets_a_checklist_of_its_own_unless_it_was_only_a_question(department, workspace, backend):
    async def manager(request, call):
        if "one more" in request.prompt:
            await call("update_plan", markdown=PLAN.format("done").replace("| 2 | Emails | to do |", "| 2 | Emails | done |"))
        elif "why" not in request.prompt:
            await call("update_plan", markdown=DONE.join(["## Steps\n\n| # | Step | Status |\n| - | - | - |\n| 1 | Cart | done |\n\n", ""]))
        return await call("finish", status="done", summary="Because." if "why" in request.prompt else "Built.")

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"]})
        await workspace.say("why?", "1.1", thread="1.0")
        await workspace.until(lambda: workspace.reactions.get("1.1") == ["white_check_mark"])
        assert workspace.checklists("1.0") == ["*Done* in demo\n✓ Cart"] and workspace.texts("1.0") == ["Built.", "Because."]
        await workspace.say("one more thing", "1.2", thread="1.0")
        await workspace.until(lambda: workspace.reactions.get("1.2") == ["white_check_mark"])
    assert workspace.checklists("1.0") == ["*Done* in demo\n✓ Cart", "*Done* in demo\n✓ Emails"], "only what is new"


@pytest.mark.parametrize("how", ["button", "words"])
async def test_a_person_stops_the_work_and_starts_it_again(department, workspace, backend, how):
    started = asyncio.Event()

    async def manager(request, call):
        if "Only the cart" in request.prompt:
            await call("update_plan", markdown=DONE)
            return await call("finish", status="done", summary="The cart works.")
        await call("update_plan", markdown=PLAN.format("working"))
        started.set()
        await asyncio.sleep(3600)

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, stop_every=0.05)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Build a shop", "1.0")
        await asyncio.wait_for(started.wait(), 20)
        await workspace.until(lambda: "Cart" in workspace.checklists("1.0")[0])
        if how == "button":
            await workspace.tap(workspace.posts[0], "Stop", user="U2")
        else:
            await workspace.say("Please stop!", "1.1", thread="1.0")
        await workspace.until(lambda: workspace.texts("1.0") and workspace.checklists("1.0")[0].startswith("*Stopped*"))
        assert "What was built so far is kept" in workspace.texts("1.0")[0]
        assert workspace.texts("1.0")[0].startswith("<@U2>" if how == "button" else "Stopped")
        assert not any(block["type"] == "actions" for block in workspace.posts[0]["blocks"])
        await workspace.say("stop", "1.2", thread="1.0")
        await workspace.until(lambda: "This is stopped already." in workspace.texts("1.0"))
        await workspace.say("Only the cart", "1.3", thread="1.0")
        await workspace.until(lambda: "The cart works." in workspace.texts("1.0"))
        await workspace.until(lambda: workspace.reactions.get("1.0") == ["white_check_mark"])
        await workspace.say("stop", "1.4", thread="1.0")
        await workspace.until(lambda: "Nothing is going on here now." in workspace.texts("1.0"))
    assert "1.4" not in workspace.reactions


async def test_as_an_agent_slack_shows_its_state_and_its_own_stop_works(department, workspace, backend, monkeypatch):
    workspace.scopes += ",assistant:write"
    started, was_told = asyncio.Event(), asyncio.Event()

    async def manager(request, call):
        if "Go on" in request.prompt:
            if "Dollars" in request.prompt:
                await was_told.wait()
            return (
                await asks(request, call)
                if "Dollars" in request.prompt
                else await call("message_human", text="In what?", expects_reply=True)
            )
        started.set()
        await asyncio.sleep(3600)

    def states():
        return [session["status"] for session in workspace.sessions]

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, stop_every=0.05)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Build a shop\nwith a cart", "1.0")
        await asyncio.wait_for(started.wait(), 20)
        await workspace.until(lambda: states() == ["processing"])
        [first] = workspace.sessions
        assert (first["channel_id"], first["thread_ts"], first["initiator_user_id"]) == ("D1", "1.0", "U1")
        assert first["title"].startswith("Build a shop")
        await workspace.press_stop("D1", "1.0")
        await workspace.until(lambda: any("What was built so far is kept" in text for text in workspace.texts("1.0")))
        assert states() == ["processing", "active"]
        await workspace.say("Go on", "1.1", thread="1.0")
        await workspace.until(lambda: states()[2:] == ["processing", "suspended"])
        monkeypatch.setattr(slack, "RENEW_SECONDS", 0)
        await workspace.say("Go on, in Dollars", "1.2", thread="1.0")
        await workspace.until(lambda: "processing" in states()[4:])
        was_told.set()
        await workspace.until(lambda: "Not euros." in workspace.texts("1.0"))
        await workspace.until(lambda: states()[-1] == "active")


async def test_a_message_that_only_begins_with_stop_is_passed_on(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.say("stop using Redis for the cart", "1.1", thread="1.0")
        await workspace.say("stop", "2.0")
    assert len((await rt.records.overview()).requests) == 2, "outside a thread there is nothing to stop"
    assert (await rt.records.get_message("msg-D1-1.1")).text == "stop using Redis for the cart"
    assert all(request.status != "stopped" for request in (await rt.records.overview()).requests)


async def asks(request, call):
    if "A person sent" in request.prompt:
        await call("message_human", text="Which currency should the **cart** show?", expects_reply=True, options=["Euros <EUR>", "Dollars"])
        return "waiting"
    await call("update_plan", markdown=DONE)
    return await call("finish", status="done", summary="Euros it is." if "Euros <EUR>" in request.prompt else "Not euros.")


async def test_a_question_tags_the_person_and_the_first_tap_answers_it(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": asks}, backend=backend)
    async with connected(rt):
        async with running(rt, ["manager"]):
            await workspace.say("Build a shop", "1.0")
            await workspace.until(lambda: len(workspace.posts) == 2)
            question = workspace.posts[1]
            assert question["text"].startswith("<@U1> Which currency"), "the notification says what it is about"
            assert [block["type"] for block in question["blocks"]] == ["section", "markdown", "actions", "context"]
            await workspace.until(lambda: workspace.checklists("1.0")[0].startswith("*Waiting for you*"))
        before = dict(question)
        await workspace.tap(before, "Euros <EUR>", user="U2")
        await workspace.tap(before, "Dollars")
        await workspace.until(lambda: question["blocks"][-2]["type"] == "context")
        assert question["blocks"][-2]["elements"][0]["text"] == "<@U2> chose *Euros &lt;EUR&gt;*"
        async with running(rt, ["manager"]):
            await workspace.until(lambda: "Euros it is." in workspace.texts("1.0"))
    [answer] = [message for message in await said(rt, "tapped this") if message.sender == PERSON]
    assert answer.text.startswith("Euros <EUR>") and "Which currency" in answer.text


async def test_the_values_of_the_buttons_fit_in_every_language(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
        [request] = (await rt.records.overview()).requests
        boss = await rt.records.first_manager(request.id)
        question = Message(request.id, boss.id, PERSON, "質問" * 400, True, options=["はい" * 37])
        await rt.send_saved(await rt.records.add_message(question))
        await workspace.until(lambda: len(workspace.posts) == 2)
    [button] = workspace.posts[1]["blocks"][-1]["elements"]
    assert len(button["value"]) <= 2000 and json.loads(button["value"])["option"] == "はい" * 37


async def test_an_app_without_the_new_permissions_still_has_all_but_the_taps(department, workspace):
    workspace.scopes = OLD_APP
    rt, _ = make_runtime(department, {"manager": asks})
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.until(lambda: len(workspace.posts) == 2)
        assert workspace.texts("1.0") == ["Which currency should the **cart** show?\n- Euros <EUR>\n- Dollars"]
        assert "'actions'" not in everything(workspace) and "stop" in str(workspace.posts[0]["blocks"][-1]).lower(), "it says how to stop"
        await workspace.say("Dollars", "1.1", thread="1.0")
        await workspace.until(lambda: workspace.checklists("1.0") == ["*Done* in demo"])
    assert workspace.reactions == {}


async def test_the_checklist_goes_on_after_a_restart_of_the_adapter(department, workspace, backend):
    rt, _ = make_runtime(department, {"manager": asks}, backend=backend)
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
    async with connected(rt), running(rt, ["manager"]):
        await workspace.until(lambda: workspace.checklists("1.0") and workspace.checklists("1.0")[0].startswith("*Waiting for you*"))
        await workspace.say("Dollars", "1.1", thread="1.0")
        await workspace.until(lambda: workspace.checklists("1.0") == ["*Done* in demo"])


async def test_a_checklist_that_someone_deleted_is_left_alone(department, workspace, monkeypatch):
    rt, _ = make_runtime(department, {"manager": asks})
    async with connected(rt) as channel:
        await workspace.say("Build a shop", "1.0")
        [request] = (await rt.records.overview()).requests

        async def gone(**_):
            raise slack.SlackApiError("no", {"ok": False, "error": "message_not_found"})

        monkeypatch.setattr(channel.web, "chat_update", gone)
        async with running(rt, ["manager"]):

            async def is_given_up():
                return not (await rt.records.thread(request.id))["is_open"]

            await until(is_given_up)
        await workspace.until(lambda: any("Which currency" in text for text in workspace.texts("1.0")))


async def test_work_that_started_by_itself_tags_whoever_wrote_last_and_only_when_it_needs_them(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
        text, by_itself = "Tidy up req-1234567890 now\nand more", "req-tidy-up-2026-12-31"
        await send_request(rt.backend, rt.names, "manager", text, "schedule", "slack-channel:C9", by_itself, True)
        boss = await rt.records.first_manager(by_itself)
        for text, expects_reply in (("All tidy.", False), ("May I delete it?", True)):
            await rt.send_saved(await rt.records.add_message(Message(boss.request_id, boss.id, PERSON, text, expects_reply)))
        await workspace.until(lambda: any("May I delete it?" in str(post) for post in workspace.posts))
    opener, tidy, question = [post for post in workspace.posts if post["channel"] == "C9"]
    assert opener["markdown_text"].startswith("**Tidy up**\nThis started by itself") and "req-" not in opener["markdown_text"]
    assert tidy["markdown_text"] == "All tidy." and question["text"].startswith("<@U1> May I")


async def test_attached_files_reach_the_manager_and_its_workers(department, workspace, backend):
    seen = {}

    def look(request):
        folder = request.cwd / "files"
        return {path.name: path.read_bytes() for path in folder.iterdir()}, request.prompt

    async def manager(request, call):
        seen.setdefault("manager", look(request))
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", name="the builder", repos=["backend"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="Built.")

    async def worker(request, call):
        seen["worker"] = look(request)
        return await call("finish_task", status="done", summary="did it")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt), connected(rt):
        files = [workspace.attach("shot.png", b"\x89PNG one"), workspace.attach("shot.png", b"\x89PNG two")]
        files += [workspace.attach("../../etc/pass wd", b"x"), workspace.attach("big.zip", b"b") | {"size": 21 * 1024 * 1024}]
        files.append(workspace.attach("secret.pdf", None))
        await workspace.say("Make it look like this", "1.0", subtype="file_share", files=files)
        await workspace.until(lambda: "Built." in workspace.texts("1.0"))
    [note] = [text for text in workspace.texts("1.0") if "could not open" in text]
    assert "big.zip: it is over 20 MB" in note and "secret.pdf: Slack does not let me read files yet" in note
    for who in ("manager", "worker"):
        found, prompt = seen[who]
        assert sorted(found.values()) == [b"x", b"\x89PNG one", b"\x89PNG two"], who
        assert all(os.sep not in name and not name.startswith(".") for name in found), found
        assert all(f"files/{name}" in prompt for name in found), prompt


async def test_names_of_files_that_would_do_harm(tmp_path):
    from vdept.runtime.attached import _free_name

    long = _free_name("報告" * 100 + ".pdf", [])
    (tmp_path / long).touch()
    assert long.endswith("告.pdf")
    for name in ("CLAUDE.md", "claude.local.md", "Agents.md", "AGENTS.override.md"):
        assert _free_name(name, []) == f"attached-{name}", "or Claude reads it as its own instructions"
    assert _free_name("claude-notes.txt", []) == "claude-notes.txt"


async def test_files_of_people_from_elsewhere_do_not_come_along(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        theirs = {"ts": "1.0", "user": "U9", "team": "T9", "text": "Look", "files": [workspace.attach("theirs.md", b"x")]}
        ours = {"ts": "1.1", "user": "U1", "team": "T1", "text": "And", "files": [workspace.attach("ours.md", b"x")]}
        workspace.earlier = [theirs, ours]
        await workspace.say("<@UBOT> fix this", "1.2", thread="1.0", channel="C1")
    assert [file.name for file in await rt.records.files("slack:T1:C1:1.0")] == ["ours.md"]


@pytest.mark.parametrize("how", ["button", "words", "Slack's own"])
async def test_a_stop_does_not_wait_for_files(department, workspace, how):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
        workspace.hold_files = asyncio.Event()
        slow = asyncio.create_task(workspace.say("Look", "2.0", subtype="file_share", files=[workspace.attach("big.png", b"png")]))
        await asyncio.sleep(0.2)
        if how == "button":
            await workspace.tap(workspace.posts[0], "Stop")
        elif how == "words":
            await workspace.say("stop", "1.1", thread="1.0")
        else:
            await workspace.press_stop("D1", "1.0")
        await workspace.until(lambda: any("What was built so far is kept" in text for text in workspace.texts("1.0")))
        assert not slow.done()
        workspace.hold_files.set()
        await slow


async def test_a_message_that_is_only_a_file_is_a_request(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("", "1.0", subtype="file_share", files=[workspace.attach("bug.png", b"png")])
        [request] = (await rt.records.overview()).requests
        assert "bug.png" in request.text and workspace.texts("1.0") == []
        await workspace.say("", "2.0", subtype="file_share", files=[workspace.attach("secret.pdf", None)])
    assert len((await rt.records.overview()).requests) == 1 and "Please write what you need." in workspace.texts("2.0")[0]


async def test_files_from_earlier_in_the_thread_and_of_a_goal_come_along(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        workspace.earlier = [{"ts": "1.0", "user": "U2", "text": "It looks broken", "files": [workspace.attach("bug.png", b"png")]}]
        await workspace.say("<@UBOT> fix this", "1.1", thread="1.0", channel="C1")
        await workspace.say("backlog Build a shop", "2.0", subtype="file_share", files=[workspace.attach("shop.pdf", b"pdf")])
    assert [file.name for file in await rt.records.files("slack:T1:C1:1.0")] == ["bug.png"]
    assert [file.name for file in await rt.records.files("slack:T1:D1:2.0")] == ["shop.pdf"]


async def test_a_file_that_slack_does_not_give_is_named(department, workspace, monkeypatch):
    monkeypatch.setattr(slack_files, "SECONDS", 0.5)
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        file = workspace.attach("a.png", b"png") | {"url_private_download": f"{workspace.address}/nowhere"}
        link = {"id": "F9", "name": "plan", "is_external": True, "url_private": "https://docs.example/1"}
        unseen = {"id": "F8", "name": "b.png", "file_access": "check_file_info"}
        await workspace.say("Build this", "1.0", subtype="file_share", files=[file, link, unseen])
        [text] = workspace.texts("1.0")
        assert len((await rt.records.overview()).requests) == 1, "the text is passed on"
    assert "b.png: Slack did not give it to me (file_not_found)" in text
    assert "a.png: Slack did not give it to me" in text and "plan: it is a link to a file outside Slack" in text


def test_stop_words():
    import re

    for text in ("stop", "Stop!", "please stop", "stop it now", "Stop everything.", "stop the work"):
        assert re.fullmatch(slack.STOP_WORDS, text, re.IGNORECASE), text
    for text in ("stop the server", "don't stop", "stop and think", "non-stop", "unstoppable"):
        assert not re.fullmatch(slack.STOP_WORDS, text, re.IGNORECASE), text


async def test_an_agent_sends_files_and_they_appear_under_its_message(department, workspace, backend):
    workspace.scopes += ",files:write"
    refused = []

    async def manager(request, call):
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it and send a picture", name="page", repos=["backend"], files=[])
        (request.cwd / "report.pdf").write_bytes(b"%PDF")
        await call("message_human", text="And the report.", files=["report.pdf"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="")

    async def worker(request, call):
        (request.cwd / "shots").mkdir()
        (request.cwd / "shots" / "page.png").write_bytes(b"\x89PNG page")
        (request.cwd / "empty.txt").touch()
        (request.cwd / "link").symlink_to("/etc/hostname")
        for path in ("nowhere.png", "../../../etc/hostname", "/etc/hostname", "link", "empty.txt", "shots"):
            refused.append(await call("message_human", text="Look", files=[path]))
        refused.append(await call("message_human", text="Look", files=["shots/page.png"] * 6))
        refused.append(await call("message_human", text=" ", files=["shots/page.png"]))
        await call("message_human", text="This is the page.", files=["shots/page.png"])
        return await call("finish_task", status="done", summary="did it")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt), connected(rt):
        await workspace.say("Build a page", "1.0")
        await workspace.until(lambda: len(workspace.shared) == 2)
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"]})
    assert workspace.shared == [("D1", "1.0", "page.png", b"\x89PNG page"), ("D1", "1.0", "report.pdf", b"%PDF")]
    assert workspace.texts("1.0") == ["This is the page.", "And the report."]
    assert len(refused) == 8 and all(answer.startswith("ERROR") for answer in refused), refused


@pytest.mark.parametrize("why", ["an older app", "Slack refuses"])
async def test_a_file_that_cannot_be_sent_is_named_once(department, workspace, why):
    async def manager(request, call):
        (request.cwd / "report.pdf").write_bytes(b"%PDF")
        await call("message_human", text="The report.", files=["report.pdf"])
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="")

    if why == "Slack refuses":
        workspace.scopes += ",files:write"
        workspace.refuse_files = "file_uploads_disabled"
    rt, _ = make_runtime(department, {"manager": manager})
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Report", "1.0")
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"]})
    text, problem = workspace.texts("1.0")
    assert text == "The report." and problem.startswith("I could not attach report.pdf: ")
    assert ("Update the Slack app" if why == "an older app" else "file uploads disabled") in problem


async def test_status_says_at_once_what_goes_on_without_a_model(department, workspace, backend):
    started = asyncio.Event()

    async def manager(request, call):
        if "Build a shop" in request.prompt:
            await call("update_plan", markdown=PLAN.format("done"))
            started.set()
            await asyncio.sleep(3600)
        return await asks(request, call)

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend, stop_every=0.05)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("status", "0.1")
        assert workspace.texts("0.1") == ["Nothing is going on right now.\n\nSpent today: $0.00 (estimates at API prices)."]
        await workspace.say("Build a shop", "1.0")
        await asyncio.wait_for(started.wait(), 20)
        await workspace.say("<@UBOT> Add a [cart]", "2.0", channel="C1")
        await workspace.until(lambda: any("Which currency" in text for text in workspace.texts("2.0")))
        await workspace.until(lambda: workspace.checklists("2.0")[0].startswith("*Waiting for you*"))
        await workspace.say("Status?", "3.0")
        [text] = workspace.texts("3.0")
        assert "**Working on**\n- [Build a shop](https://acme.slack.com/archives/D1/p10): 1 of 2 steps done" in text
        assert "**Waiting for you**\n- [Add a (cart)](https://acme.slack.com/archives/C1/p20): asks: Which currency" in text
        await workspace.say("what's going on", "1.1", thread="1.0")
        [text] = workspace.texts("1.0")
        assert text.startswith("1 of 2 steps done.\n- The manager, for ") and "Spent on it" in text
        await workspace.say("stop", "1.2", thread="1.0")
        await workspace.say("status", "4.0")
        assert "**Stopped**\n- [Build a shop]" in workspace.texts("4.0")[0]
        await workspace.say("status", "1.3", thread="1.0")
        assert workspace.texts("1.0")[-1].startswith("Stopped, 1 of 2 steps done.")
    assert len((await backend.records.overview()).requests) == 2, "asking started nothing"


def test_only_a_plain_question_is_a_status_question():
    from vdept.channels.at_a_glance import is_status

    for text in (
        "status",
        "Status?",
        "!status",
        "whats going on",
        "What’s going on?",
        "what is happening right now",
        "What are you working on?",
    ):
        assert is_status(text), text
    for text in ("status page is down", "what's going on with the cart", "fix the status", "what are you"):
        assert not is_status(text), text


async def test_a_changed_message_reaches_whoever_got_it(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("Build a shop in red", "1.0")
        await workspace.say("With a cart", "1.1", thread="1.0")
        await workspace.change("1.0", "Build a shop in red", "Build a shop in blue")
        await workspace.change("1.0", "Build a shop in red", "Build a shop in blue")  # Slack says it again
        await workspace.change("1.1", "With a cart", "With two carts", thread="1.0")
        await workspace.change("1.1", "With two carts", None, thread="1.0")
        await workspace.change("1.1", "With two carts", "With two carts", thread="1.0")  # only a preview was added
        await workspace.change("7.0", "Never seen", "Still not for us", channel="C1")
        await workspace.change("1.0", "Build a shop in red", "x", bot_id="B1")
        [request] = (await backend.records.overview()).requests
        boss = await backend.records.first_manager(request.id)
        said = [message.text for message in await backend.records.messages([request.id]) if message.recipient == boss.id]
    assert len(said) == 4, said
    assert "It now says:\n\nBuild a shop in blue" in said[1] and "Before, it said:\n\nBuild a shop in red" in said[1]
    assert "With two carts" in said[2] and "deleted an earlier message" in said[3]
    assert workspace.texts("1.0") == [], "the person sees nothing new"


async def test_a_question_stays_open_when_the_person_only_changes_an_earlier_message(department, workspace, backend):
    turns, was_told = [], asyncio.Event()

    async def manager(request, call):
        turns.append(request.prompt)
        if "changed an earlier message" in request.prompt:
            was_told.set()
            return "nothing changes"
        return await asks(request, call)

    rt, _ = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Biuld a shop", "1.0")
        await workspace.until(lambda: workspace.checklists("1.0")[0].startswith("*Waiting for you*"))
        await workspace.change("1.0", "Biuld a shop", "Build a shop")
        await asyncio.wait_for(was_told.wait(), 20)
        await asyncio.sleep(1)
        assert len(turns) == 2, "nothing woke it, because an answer is still due"
        assert workspace.checklists("1.0")[0].startswith("*Waiting for you*")
        await workspace.say("status", "2.0")
        assert "asks: Which currency" in workspace.texts("2.0")[0]
        await workspace.say("Dollars", "1.1", thread="1.0")
        await workspace.until(lambda: "Not euros." in workspace.texts("1.0"))


async def test_a_change_does_not_start_an_agent_that_had_finished(department, workspace, backend):
    turns, was_told = [], asyncio.Event()

    async def manager(request, call):
        if "It now says" in request.prompt:
            was_told.set()
            return "nothing changes"
        if "A person sent" in request.prompt:
            return await call("assign_task", role="worker", task="Build it", files=[])
        return await call("message_human", text="Go on?", expects_reply=True)

    async def worker(request, call):
        turns.append("worker")
        return await call("finish_task", status="blocked", summary="I need a key")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with running(rt), connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.until(lambda: workspace.checklists("1.0")[0].startswith("*Waiting for you*"))
        [worker_id] = [m.agent.id for m in (await backend.records.overview()).members if m.agent.role == "worker"]
        await workspace.say(f"{worker_id}: Teh key is blue", "1.1", thread="1.0")
        await workspace.until(lambda: any("I need a key" in text for text in workspace.texts("1.0")))
        await workspace.change("1.1", f"{worker_id}: Teh key is blue", f"{worker_id}: The key is blue", thread="1.0")
        await asyncio.wait_for(was_told.wait(), 20)
        await asyncio.sleep(0.5)
    assert turns == ["worker", "worker"]


async def test_an_earlier_post_in_the_thread_is_not_what_started_the_request(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        workspace.earlier = [{"ts": "1.0", "user": "U2", "text": "Build"}]
        await workspace.say("<@UBOT> Build a shop", "1.1", thread="1.0", channel="C1")
        await workspace.change("1.0", "Build", None, channel="C1", user="U2")
        [request] = (await rt.records.overview()).requests
        assert request.status == "working"
        await workspace.change("1.1", "<@UBOT> Build a shop", None, channel="C1", thread="1.0")
        [request] = (await rt.records.overview()).requests
        assert request.status == "stopped"


async def test_a_change_to_a_goal_is_not_dropped(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("backlog add Build a shop", "1.0")
        await workspace.say("With a cart", "1.1", thread="1.0")
        await workspace.change("1.1", "With a cart", "Without a cart", thread="1.0")
        assert "`backlog change 1 <goal>`" in workspace.texts("1.0")[-1] and "still on the list" in workspace.texts("1.0")[-1]
        boss, task = new_request("manager", "", "backlog")
        await backend.records.start_goal(1, boss, task, [])
        await workspace.change("1.1", "With a cart", "Without a cart", thread="1.0")
    [change] = await said(rt, "Without a cart")
    assert change.recipient == boss.id and "With a cart" in change.text and not change.can_answer


async def test_deleting_the_message_that_added_a_goal_stops_it_wherever_it_was_written(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("backlog add Build a shop", "1.1", thread="1.0")
        boss, task = new_request("manager", "", "backlog")
        await backend.records.start_goal(1, boss, task, [])
        await workspace.change("1.1", "backlog add Build a shop", None, thread="1.0")
    assert "so I stopped" in workspace.texts("1.0")[-1]
    assert (await backend.records.stopped(boss.request_id)).is_stopped


async def test_a_change_does_not_start_a_finished_manager_when_only_a_worker_goes_on(department, workspace, backend):
    async def manager(request, call):
        if "A person sent" in request.prompt:
            await call("assign_task", role="worker", task="Build it", name="the builder")
            return "waiting"
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="Built")

    async def worker(request, call):
        return await call("finish_task", status="done", summary="Nothing to change")

    rt, _ = make_runtime(department, {"manager": manager, "worker": worker}, backend=backend)
    async with connected(rt):
        async with running(rt, ["manager", "worker"]):
            await workspace.say("Build a shop", "1.0")
            await workspace.say("In euros", "1.1", thread="1.0")
            await workspace.until(lambda: workspace.checklists("1.0")[-1].startswith("*Done*"))
        [overview] = [await backend.records.overview()]
        builder = next(member.agent for member in overview.members if member.agent.role == "worker")
        boss = await backend.records.first_manager(builder.request_id)
        await workspace.say(f"{builder.id}: and a cart", "1.2", thread="1.0")
        assert await backend.records.request_status(builder.request_id) == "working"
        before = await backend.records.latest_task(boss.id)
        await workspace.change("1.1", "In euros", "In dollars", thread="1.0")
    assert (await backend.records.latest_task(boss.id)).id == before.id and not await said(rt, "In dollars")


async def test_what_is_over_does_not_start_again_because_of_a_typo(department, workspace, backend):
    async def manager(request, call):
        await call("update_plan", markdown=DONE)
        return await call("finish", status="done", summary="Built.")

    rt, harness = make_runtime(department, {"manager": manager}, backend=backend)
    async with running(rt, ["manager"]), connected(rt):
        await workspace.say("Biuld a shop", "1.0")
        await workspace.until(lambda: workspace.reactions == {"1.0": ["white_check_mark"]})
        await workspace.change("1.0", "Biuld a shop", "Build a shop")
        await workspace.change("1.0", "Build a shop", None)
        [request] = (await backend.records.overview()).requests
        assert request.status == "done" and await backend.records.messages([request.id]) == []


async def test_deleting_the_message_that_started_the_work_stops_it(department, workspace, backend):
    rt, _ = make_runtime(department, {}, backend=backend)
    async with connected(rt):
        await workspace.say("Build a shop", "1.0")
        await workspace.change("1.0", "Build a shop", None)
        await workspace.say("Build a zoo", "2.0")
        await workspace.change("2.0", "Build a zoo", "stop")
        assert {request.status for request in (await backend.records.overview()).requests} == {"stopped"}
    assert workspace.texts("1.0")[0].startswith("You deleted the message that started this, so I stopped.")
    assert workspace.texts("2.0")[0].startswith("Stopped.")


async def test_a_mention_that_was_forgotten_and_added_later_starts_the_request(department, workspace):
    rt, _ = make_runtime(department, {})
    async with connected(rt):
        await workspace.say("Build a shop", "1.0", channel="C1")
        await workspace.change("1.0", "Build a shop", "<@UBOT> Build a shop", channel="C1")
    assert [request.text for request in (await rt.records.overview()).requests] == ["Build a shop"]

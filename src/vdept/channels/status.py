"""The status command (R36): who is on what, how it stands and what it cost, from the records (R48)."""

from __future__ import annotations

from ..department.config import DailyLimit
from ..records.base import RECENT_DAYS, Member, Overview, Records, Run
from ..records.describe import cost, duration, first_line, without_cost


def render(overview: Overview) -> str:
    """The open requests and what finished lately."""
    runs = [run for member in overview.members for run in member.runs] + overview.reviews
    if not overview.members and not runs:
        return f"Nothing is open, and nothing finished in the last {RECENT_DAYS} days."
    by_request = {r.id: [m for m in overview.members if m.agent.request_id == r.id] for r in overview.requests}
    rows = [_agent_row(member) for members in by_request.values() for member in members]
    rows += [_review_row([run for run in overview.reviews if run.about == url]) for url in dict.fromkeys(r.about for r in overview.reviews)]
    costs = [f"{request_id} {cost(run for m in members for run in m.runs)}" for request_id, members in by_request.items()]
    costs += [f"reviews of pull requests {cost(overview.reviews)}"] if overview.reviews else []
    roles = sorted({run.role for run in runs})
    lines = [
        _table(["AGENT", "NAME", "REQUEST", "STATE", "RUNS", "COST", "LAST"], rows),
        "",
        "Cost by request: " + ", ".join(costs),
        *(["Cost by role:    " + ", ".join(f"{role} {cost(run for run in runs if run.role == role)}" for role in roles)] if runs else []),
        _total(runs),
        *_waiting(overview),
        *_paused(overview),
        "",
        f"Shown: what is open or finished in the last {RECENT_DAYS} days. `vd status <request id>` shows each run of one request, however old.",
    ]
    return "\n".join(lines)


def render_request(overview: Overview) -> str:
    """One request, with every run."""
    [request] = overview.requests
    agents = [_agent_row(member) for member in overview.members]
    history = sorted(((run, member) for member in overview.members for run in member.runs), key=lambda pair: pair[0].started_at)
    lines = [
        f"{request.id} ({request.status}): {first_line(request.text, 200)}",
        "",
        _table(["AGENT", "NAME", "STATE", "RUNS", "COST", "LAST"], [row[:2] + row[3:] for row in agents]),
        "",
        _table(["STARTED", "TOOK", "AGENT", "RESULT", "COST", "ERROR"], [_run_row(run, member) for run, member in history]),
        "",
        _total([run for run, _ in history]),
        *_waiting(overview),
        *_paused(overview),
    ]
    return "\n".join(lines)


def _waiting(overview: Overview) -> list[str]:
    pulls = overview.open_pulls
    return ["", "Waiting to be merged on GitHub:", *(f"  {p.url} ({p.agent_id})" for p in pulls)] if pulls else []


def _paused(overview: Overview) -> list[str]:
    if not overview.paused_for:
        return []
    return ["", f"Paused: the usage limit of the Claude plan is reached. The agents try again in {duration(overview.paused_for)}."]


def _agent_row(member: Member) -> list[str]:
    agent, runs = member.agent, member.runs
    last = member.task.result or (runs[-1].error if runs else "") or member.task.instructions
    return [agent.id, agent.name, agent.request_id, member.state, str(len(runs)), cost(runs), first_line(last, 60)]


def _review_row(runs: list[Run]) -> list[str]:
    """The reviews of one pull request."""
    last = runs[-1]
    return [
        last.about.removeprefix("https://github.com/"),
        last.role,
        "",
        last.result,
        str(len(runs)),
        cost(runs),
        first_line(last.error, 60),
    ]


def _run_row(run: Run, member: Member) -> list[str]:
    cut_off = run.result is None and member.agent.machine is None  # no machine has taken the agent on since
    result = run.result or ("crashed" if cut_off else "working")
    took = "?" if run.seconds is None or cut_off else duration(run.seconds)
    started = run.started_at.astimezone().strftime("%b %d %H:%M:%S")
    return [started, took, member.agent.label, result, cost([run]), first_line(run.error, 60)]


def _total(runs: list[Run]) -> str:
    total = f"Total: {cost(runs)} (estimates at API prices)"
    if unknown := without_cost(runs):
        total += f". Not in it: {unknown} run{'s' if unknown > 1 else ''} still going or cut off, which cost something too"
    return total


def _table(head: list[str], rows: list[list[str]]) -> str:
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    return "\n".join("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in [head, *rows])


async def spent_today(limit: DailyLimit | None, records: Records) -> str:
    """Reviews of pull requests apart, because they do not count for the limit (R62)."""
    zone = limit.time_zone if limit else "UTC"
    spent, on_reviews = await records.spent_today(zone), await records.spent_today(zone, on_reviews=True)
    of, reviews = f" of ${limit.usd:.2f}" if limit else "", f", and ${on_reviews:.2f} on reviews of pull requests" if on_reviews else ""
    return f"Spent today: ${spent:.2f}{of}{reviews} (estimates at API prices)."

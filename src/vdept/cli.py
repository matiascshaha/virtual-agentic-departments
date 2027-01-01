"""The vd command line: init, validate, upgrade, build, push, generate, deploy, ship, setup, run, ask, reply, stop, backlog, slack, review, github-token, status, watch, dev-server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import tempfile
from collections.abc import AsyncGenerator
from functools import partial
from importlib import resources
from pathlib import Path

import typer

from .backends.base import Backend
from .channels import terminal
from .department.config import NAME_RE, NAME_RULE, AgentSpec, ConfigError, load_project
from .git import GitError
from .messages.envelope import Envelope
from .messages.naming import Names
from .passwords import keep_from_agents, without_password
from .records.local import PORT as DATABASE_PORT
from .records.local import NoPostgres, local_url, start_postgres, stop_postgres, wait_until_ready

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Virtual Department: run a department of agents.")

DEFAULT_NATS = os.environ.get("VD_NATS", "nats://localhost:4222")
PathArg = typer.Option(Path("."), "--path", "-p", help="Department folder (holds project.yaml).")
NatsOpt = typer.Option(DEFAULT_NATS, "--nats", help="NATS server URL (or set VD_NATS).")
DatabaseOpt = typer.Option(local_url(), "--database", envvar="VD_DATABASE", show_envvar=False, help="Postgres URL (or set VD_DATABASE).")


def _fail(message: str) -> None:
    typer.secho(message, fg="red", err=True)
    raise typer.Exit(1)


@app.command()
def init(
    path: Path = typer.Argument(Path("."), help="Folder to create the department in."),
    project: str = typer.Option(None, help="Project name; defaults to the folder name."),
) -> None:
    """Create a department skeleton: project.yaml, a manager and sample workers (R30)."""
    path = path.resolve()
    name = project or path.name
    if not NAME_RE.match(name):
        _fail(f"Project name {name!r} {NAME_RULE}. Pass --project.")
    if (path / "project.yaml").exists():
        _fail(f"{path / 'project.yaml'} already exists.")
    template = resources.files("vdept") / "templates" / "department"
    with resources.as_file(template) as src:
        shutil.copytree(src, path, dirs_exist_ok=True)
    project_file = path / "project.yaml"
    project_file.write_text(project_file.read_text().replace("__PROJECT__", name))
    (path / ".gitignore").write_text(".vdept/\n.env\n")
    typer.echo(f"Created department {name!r} in {path}")
    typer.echo("Next: add your repos or your GitHub organization to project.yaml, then run `vd validate`.")


@app.command("validate")
def validate_cmd(path: Path = PathArg) -> None:
    """Check every agent file and reference before shipping (R26)."""
    dept, registry = _validated(path)
    managers = ", ".join(registry.managers())
    org = dept.project.github_org
    repos = f"the repos of github.com/{org}" if org else f"{len(dept.project.repos)} repos"
    typer.secho(f"OK: {len(dept.agents)} agents ({managers} as manager), {repos}.", fg="green")


def _validated(path: Path, *, upgrade: bool = False):
    """Validate the department, its agents' skills included, and compile its registry; any error stops the command (R26)."""
    from .department.registry import compile_registry, write_registry
    from .department.validate import validate

    dept, issues = validate(path.resolve())
    if dept is None:
        for issue in issues:
            typer.secho(f"error  {issue}", fg="red")
        _fail(f"{len(issues)} error(s).")
    registry = compile_registry(dept.project, dept.agents)
    write_registry(dept.root, registry)
    if not _in_agent_image():
        with tempfile.TemporaryDirectory(prefix="vdept-skills-") as skills:
            asyncio.run(_gather_skills(dept.root, dept.agents, Path(skills), upgrade=upgrade))
    return dept, registry


def _in_agent_image() -> bool:
    """`vd build` already put the agent's skills in its image, and left out the files they came from."""
    return "VD_AGENT" in os.environ


async def _gather_skills(root: Path, agents: dict[str, AgentSpec], dest: Path, *, upgrade: bool = False) -> None:
    from .department.skills import LOCK_FILE, SkillError, gather

    try:
        changed = await gather(root, agents, dest, upgrade=upgrade)
    except SkillError as e:
        _fail(str(e))
    for link, commit in changed.items():
        typer.echo(f"Locked {link} at {commit[:12]}")
    if changed:
        typer.echo(f"Commit {LOCK_FILE}, so every build uses these commits.")


RegistryOpt = typer.Option(
    None, "--registry", help="Image registry, such as ghcr.io/you. Default: VD_REGISTRY, then the chart's values.yaml."
)
VersionOpt = typer.Option(None, "--version", help="Image version. Default: the department's git commit.")
AgentOpt = typer.Option(None, "--agent", "-a", help="Only these agents (repeatable). Default: all.")


@app.command()
def upgrade(path: Path = PathArg) -> None:
    """Move every linked skill to the newest commit of its branch or tag, in vd.lock (R10)."""
    _validated(path, upgrade=True)
    typer.secho("Linked skills are at their newest commits.", fg="green")


@app.command()
def build(path: Path = PathArg, registry: str = RegistryOpt, version: str = VersionOpt, agent: list[str] = AgentOpt) -> None:
    """Build the base image, one image per environment and one per agent (R17, R18). Validation errors stop it."""
    from .deploy import images
    from .deploy.chart import registry_from_values

    dept, _ = _validated(path)
    try:
        reg = images.resolve_registry(registry, registry_from_values(dept.root))
        ver = images.image_version(dept.root, version)
        built = images.build(dept, ver, reg, agent or None, log=typer.echo)
    except images.ImageError as e:
        _fail(str(e))
    typer.secho(f"Built {len(built)} image(s) at version {ver}:", fg="green")
    for image in built:
        typer.echo(f"  {image.remote or image.local}")
    if reg is None:
        typer.echo("No registry set, so the images are local only. Pass --registry or set VD_REGISTRY to push them.")


@app.command()
def push(path: Path = PathArg, registry: str = RegistryOpt, version: str = VersionOpt, agent: list[str] = AgentOpt) -> None:
    """Push the agent images to the registry, with your existing Docker login (R17)."""
    from .department.validate import validate
    from .deploy import images
    from .deploy.chart import registry_from_values

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    try:
        reg = images.resolve_registry(registry, registry_from_values(dept.root))
        if reg is None:
            _fail("No registry set. Pass --registry (for example ghcr.io/you) or set VD_REGISTRY.")
        ver = images.image_version(dept.root, version)
        pushed = images.push(dept, ver, reg, agent or None, log=typer.echo)
    except images.ImageError as e:
        _fail(f"{e} Did you run `vd build` for this version?")
    typer.secho(f"Pushed {len(pushed)} image(s) at version {ver}.", fg="green")


@app.command()
def generate(
    path: Path = PathArg,
    registry: str = RegistryOpt,
    version: str = VersionOpt,
    out: Path = typer.Option(None, "--out", "-o", help="Where to write the chart. Default: deploy/chart in the department."),
) -> None:
    """Render one Helm chart for the whole department (R16, R18). Validation errors stop it."""
    dept, _ = _validated(path)
    target = _write_chart(dept, registry, version, out)
    typer.echo(f"Next: helm upgrade --install {dept.project.project} {target}  (or `vd deploy`)")


def _write_chart(dept, registry: str | None, version: str | None, out: Path | None) -> Path:
    """Generate the chart for a validated department and say where it went."""
    from .deploy import chart, images

    target = (out or dept.root / chart.DEFAULT_OUT).resolve()
    try:
        reg = images.resolve_registry(registry)  # values.yaml already holds its own registry
        ver = images.image_version(dept.root, version)
    except images.ImageError as e:
        _fail(str(e))
    before = chart.read_values(target)
    chart.generate(dept, ver, reg, target)
    for change in chart.changed_min_copies(before, chart.read_values(target)):
        typer.echo(change)
    typer.secho(f"Wrote the Helm chart for {dept.project.project} at version {ver} to {target}", fg="green")
    return target


NamespaceOpt = typer.Option(None, "--namespace", "-n", help="Kubernetes namespace. Default: your kube context's.")
ContextOpt = typer.Option(None, "--context", help="kube context (the cluster). Default: the current one.")
WaitOpt = typer.Option(False, "--wait", help="Wait until every agent is ready (helm --wait).")
TimeoutOpt = typer.Option("5m", "--timeout", help="How long --wait waits, such as 5m.")
ValuesOpt = typer.Option(
    None, "--values", "-f", exists=True, dir_okay=False, resolve_path=True,
    help="A cluster's own settings, on top of the chart's values.yaml (repeatable). Its image.registry is where the images go.",
)  # fmt: skip
ChartOpt = typer.Option(None, "--out", "-o", help="Where the chart goes. Default: deploy/chart in the department.")


def _deploy(dept, registry: str | None, version: str | None, out: Path | None, target, wait: bool, timeout: str, files: list[Path]) -> None:
    from .deploy import chart, helm

    chart_dir = _write_chart(dept, registry, version, out)
    values = chart.with_changes(chart.read_values(chart_dir) or {}, chart.read_files(files))
    try:
        for warning in helm.preflight(values, target):
            typer.secho(f"warning  {warning}", fg="yellow")
        release = dept.project.project
        typer.echo(f"Installing {release} with Helm")
        helm.install(release, chart_dir, target, wait, timeout, files)
    except helm.DeployError as e:
        _fail(str(e))
    where = " ".join(
        filter(None, [target.kube_context and f"context {target.kube_context}", target.namespace and f"namespace {target.namespace}"])
    )
    typer.secho(f"Deployed {release}" + (f" to {where}" if where else "") + ".", fg="green")
    typer.echo(
        f"Watch it: kubectl get pods -l app.kubernetes.io/part-of={release}" + (f" -n {target.namespace}" if target.namespace else "")
    )


@app.command()
def deploy(
    path: Path = PathArg,
    registry: str = RegistryOpt,
    version: str = VersionOpt,
    namespace: str = NamespaceOpt,
    context: str = ContextOpt,
    wait: bool = WaitOpt,
    timeout: str = TimeoutOpt,
    values: list[Path] = ValuesOpt,
    out: Path = ChartOpt,
) -> None:
    """Regenerate the chart and install it with Helm (R18). A convenience: `vd generate` is the canonical step."""
    from .deploy.helm import Target

    dept, _ = _validated(path)
    _deploy(dept, registry, version, out, Target(namespace, context), wait, timeout, values or [])


@app.command()
def ship(
    path: Path = PathArg,
    registry: str = RegistryOpt,
    version: str = VersionOpt,
    namespace: str = NamespaceOpt,
    context: str = ContextOpt,
    wait: bool = WaitOpt,
    timeout: str = TimeoutOpt,
    values: list[Path] = ValuesOpt,
    out: Path = ChartOpt,
) -> None:
    """Build, push and deploy in one go (R18), all at the same version."""
    from .deploy import images
    from .deploy.chart import read_files, registry_from_values, registry_in
    from .deploy.helm import Target

    dept, _ = _validated(path)
    theirs = registry_in(read_files(values or []))
    if registry and theirs:
        _fail("Both --registry and image.registry in a --values file say where the images go. Leave one out.")
    try:
        reg = images.resolve_registry(registry or theirs, registry_from_values(dept.root, out.resolve() if out else None))
        if reg is None:
            _fail("No registry set, and the cluster needs one to pull from. Pass --registry (for example ghcr.io/you) or set VD_REGISTRY.")
        ver = images.image_version(dept.root, version)
        images.build(dept, ver, reg, log=typer.echo)
        images.push(dept, ver, reg, log=typer.echo)
    except images.ImageError as e:
        _fail(str(e))
    typer.secho(f"Built and pushed {len(dept.agents)} image(s) at version {ver}.", fg="green")
    # A cluster's own registry stays in its file: values.yaml is for all of them.
    _deploy(dept, None if theirs else reg, ver, out, Target(namespace, context), wait, timeout, values or [])


@app.command()
def setup(path: Path = PathArg, nats_url: str = NatsOpt, database: str = DatabaseOpt) -> None:
    """Create the database's tables, and every stream, bucket and role queue on the bus (the one-time setup step, R16). Idempotent."""
    from .department.validate import validate
    from .deploy.chart import queues

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")

    async def main() -> None:
        names = Names(dept.project.project)
        backend = await _connect(nats_url, database, names)  # connecting creates the tables, streams and buckets
        count = 0
        for name, spec in dept.agents.items():
            for q in queues(names, name, spec.header.kind):
                await backend.bus.ensure_consumer(q.subject, q.consumer)
                count += 1
        await backend.close()
        typer.secho(f"OK: tables, streams, buckets and {count} role queues ready on {without_password(nats_url)}.", fg="green")

    asyncio.run(main())


@app.command()
def run(
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
    role: list[str] = typer.Option(None, "--role", "-r", help="Run only these roles (repeatable). Default: all."),
    copies: int = typer.Option(None, help="Copies of each role in this process. Default: what limits.max_agents allows."),
    workdir: Path = typer.Option(None, resolve_path=True, help="Where task workspaces go. Default: a temp folder."),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Run the department's agents against a NATS server and a Postgres database, until Ctrl-C."""
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(_run(path.resolve(), nats_url, database, role or None, copies, workdir))


async def _run(root: Path, nats_url: str, database: str, roles: list[str] | None, copies: int | None, workdir: Path | None) -> None:
    from .deploy.images import SKILLS_DIR
    from .harness.claude import ClaudeHarness
    from .reviewer.runner import APP_KEY, take_app
    from .runtime.department import InvalidDepartment, load_runtime, start
    from .runtime.repos import refresh

    try:
        project = load_project(root)
    except ConfigError as e:
        _fail(str(e))
    backend = await _connect(nats_url, database, Names(project.project))
    reviewer_app = take_app(project.pull_reviews.app_id)  # out of the environment before an agent starts
    keep_from_agents()
    work = workdir or Path(tempfile.mkdtemp(prefix="vdept-"))
    try:
        rt = load_runtime(root, backend, ClaudeHarness(), work)
    except InvalidDepartment as e:
        await backend.close()
        _fail(f"Validation failed:\n{e}")
    unknown = [r for r in roles or [] if r not in rt.agents]
    if unknown:
        await backend.close()
        _fail(f"Unknown roles: {', '.join(unknown)}")
    rt.reviewer_app = reviewer_app
    for name in roles or rt.agents:
        if rt.agents[name].is_reviewer and reviewer_app is None:
            await backend.close()
            _fail(
                f"The {name} needs a GitHub App of its own: put its ID in project.yaml, as app_id under pull_reviews, "
                f"and a private key made on the App's page in {APP_KEY}."
            )
        for server, spec in rt.agents[name].header.mcp_servers.items():
            if missing := sorted(spec.variables - os.environ.keys()):
                await backend.close()
                _fail(f"agents/{name}.md: the MCP server {server} needs {', '.join(missing)} in the environment")
    if _in_agent_image():
        rt.skills_dir = root / SKILLS_DIR
    else:
        rt.skills_dir = Path(tempfile.mkdtemp(prefix="vdept-skills-"))
        await _gather_skills(root, rt.agents, rt.skills_dir)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    if copies is None and _in_agent_image():
        copies = 1  # the cluster runs more copies of the image instead
    tasks = start(rt, stop, roles, copies)
    most = rt.registry.limits.max_agents
    if project.github_org:
        try:
            await refresh(rt)
            typer.echo(f"{len(rt.repos)} repos: {', '.join(rt.repos)}")
        except GitError as e:  # the agents try again, and report it
            typer.secho(f"warning  {e}", fg="yellow")
    typer.echo(
        f"Running {', '.join(roles or rt.agents)}, at most {most} agents at once, on {without_password(nats_url)}. Workspaces in {work}. Ctrl-C to stop."
    )
    await stop.wait()
    if seconds := _seconds("VD_STOP_WAIT"):
        typer.echo("Stopping: no new task starts, and one at work gets time to finish.")
        await asyncio.wait(tasks, timeout=seconds)
    typer.echo("Stopping: open work stays in the records and resumes on the next run.")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await backend.close()


def _seconds(variable: str) -> float:
    """How long to wait for something, 0 by default. The chart sets both of these:

    VD_NATS_WAIT, for NATS and Postgres to come up: in a cluster the agents can start before they are ready.
    VD_STOP_WAIT, for the task at work when this copy is told to stop: a cluster with less to do stops any copy, not one that is idle.
    """
    try:
        return max(0.0, float(os.environ.get(variable) or 0))
    except ValueError:
        _fail(f"{variable} must be a number of seconds, not {os.environ[variable]!r}.")


async def _connect(nats_url: str, database: str, names: Names):
    from .backends.nats import BackendUnavailable, nats_backend
    from .records.postgres import RecordsUnavailable, open_records

    loop = asyncio.get_running_loop()
    deadline = loop.time() + _seconds("VD_NATS_WAIT")
    delay, records = 1.0, None
    while True:
        try:
            records = records or await open_records(database, names.schema)
            return await nats_backend(nats_url, names, records)
        except (BackendUnavailable, RecordsUnavailable) as e:
            if loop.time() + delay > deadline:
                if records:
                    await records.aclose()
                _fail(str(e))
            typer.echo(f"Waiting for {f'NATS at {without_password(nats_url)}' if records else 'Postgres'} ...", err=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 10.0)


async def _bus(root: Path, nats_url: str, database: str):
    try:
        project = load_project(root)
    except ConfigError as e:
        _fail(str(e))
    names = Names(project.project)
    return project, names, await _connect(nats_url, database, names)


@app.command()
def ask(
    text: str = typer.Argument(..., help="What you want built or done."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
    target: str = typer.Option(None, help="The manager to send it to. Default: the first channel's target."),
    wait: bool = typer.Option(True, help="Stay and print updates until the request is done."),
) -> None:
    """Send a request to the department, as a channel message (the terminal channel)."""

    async def main() -> None:
        project, names, backend = await _bus(path.resolve(), nats_url, database)
        manager = target or (project.channels[0].target if project.channels else "manager")
        stream = terminal.outbox(backend.bus, names)
        request_id = await terminal.send_request(backend, names, manager, text, conversation=terminal.conversation())
        typer.echo(f'Sent {request_id} to {manager}. To add something later, from this folder: vd reply "..."')
        if wait:
            await _watch(stream, backend, request_id)
        await backend.close()

    asyncio.run(main())


async def _watch(stream: AsyncGenerator[Envelope], backend: Backend, request_id: str) -> None:
    """Print what the agents tell the person, until the request is done."""
    with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
        async with contextlib.aclosing(stream):  # before the connection it reads from closes
            async for env in stream:
                if env.request_id != request_id:
                    continue
                typer.echo("\n" + terminal.render(env))
                if terminal.is_final(env) or await backend.records.request_status(request_id) == "done":
                    break


@app.command("start-due")
def start_due(path: Path = PathArg, nats_url: str = NatsOpt, database: str = DatabaseOpt) -> None:
    """Start what is due, then stop: schedules (R39), the backlog (R61) and events (R63). For the scheduler of this computer or cluster."""
    from .department.validate import validate
    from .runtime import backlog, main_checks, schedules

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    managers = [name for name, spec in dept.agents.items() if spec.is_manager]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def main() -> None:
        project, names, backend = await _bus(path.resolve(), nats_url, database)
        try:
            started = await schedules.start_due(project, backend, names)
            started += await main_checks.start_failing(project, backend, names, managers)
            started += await backlog.go_on(project, backend, names, managers)
        finally:
            await backend.close()
        typer.echo(f"Started {', '.join(started)}." if started else "Nothing to start.")

    asyncio.run(main())


@app.command()
def reply(
    text: str = typer.Argument(..., help="Your answer, or what you want added or changed."),
    to: str = typer.Option(None, help="An agent id or a request id. Default: the latest request sent from this folder."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
    wait: bool = typer.Option(None, help="Stay and print updates until the request is done. Default: only if it had finished."),
) -> None:
    """Write to an agent or a request, also when it has finished: it goes on with its memory (R47)."""
    from .department.validate import validate

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    managers = [name for name, spec in dept.agents.items() if spec.is_manager]

    async def main() -> None:
        _, names, backend = await _bus(path.resolve(), nats_url, database)
        try:
            recipient = to or await backend.records.latest_request(terminal.conversation())
            if recipient is None:
                _fail("No request was sent from this folder. Give a request or an agent with --to; `vd status` lists them.")
            stream = terminal.outbox(backend.bus, names)
            agent, had_finished = await terminal.send_reply(backend, names, managers, recipient, text)
            again = " It had finished, and now goes on." if had_finished else ""
            typer.echo(f"Sent to {agent.id} for {agent.request_id}.{again}")
            if had_finished if wait is None else wait:
                await _watch(stream, backend, agent.request_id)
        except terminal.NoSuchAgent as e:
            _fail(str(e))
        finally:
            await backend.close()

    asyncio.run(main())


@app.command()
def stop(
    request: str = typer.Argument(None, help="A request id. Default: the latest request sent from this folder."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
) -> None:
    """Stop the work on a request (R68). What was built so far is kept, and it goes on when you write to it with `vd reply`."""
    from .department.validate import validate

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    managers = [name for name, spec in dept.agents.items() if spec.is_manager]

    async def main() -> None:
        _, _, backend = await _bus(path.resolve(), nats_url, database)
        try:
            request_id = request or await backend.records.latest_request(terminal.conversation())
            if request_id is None:
                _fail("No request was sent from this folder. Give a request id; `vd status` lists them.")
            if await backend.records.request_status(request_id) is None:
                _fail(f"There is no request {request_id!r}. `vd status` lists them.")
            if not await backend.records.stop(request_id, managers):
                _fail(f"{request_id} is done or stopped already.")
        finally:
            await backend.close()
        typer.echo(f'Stopped {request_id}. What was built so far is kept. To go on: vd reply --to {request_id} "..."')

    asyncio.run(main())


@app.command()
def backlog(
    words: list[str] = typer.Argument(None, help="Nothing to see the list, or: add <goal>, change 12 <goal>, move 12 1, remove 12."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
) -> None:
    """The goals that VD works through by itself, one after the other: see, add, change, move or remove them (R61)."""
    from .channels.backlog import BacklogCommands, parse
    from .department.validate import validate

    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    managers = [name for name, spec in dept.agents.items() if spec.is_manager]

    async def main() -> None:
        project, _, backend = await _bus(path.resolve(), nats_url, database)
        commands, command = BacklogCommands(backend, project, managers, start="vd backlog"), parse(" ".join(words or []))
        thread = project.backlog and project.backlog.conversation
        try:
            answer = await commands.answer(command, thread)
        finally:
            await backend.close()
        if command is None:
            _fail(answer)
        typer.echo(answer)
        if command.name == "add" and not thread:
            typer.echo("`vd backlog` shows how it is doing. To hear of it in Slack, add it there or set backlog.slack_channel.")

    asyncio.run(main())


@app.command()
def slack(path: Path = PathArg, nats_url: str = NatsOpt, database: str = DatabaseOpt) -> None:
    """Connect the department to Slack, until Ctrl-C: people write to it there, and its answers come back in the thread (R31)."""
    from slack_sdk.errors import SlackApiError

    from .channels.slack import APP_TOKEN, BOT_TOKEN, connect, create_app_url
    from .department.validate import validate

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    dept, issues = validate(path.resolve())
    if dept is None:
        _fail(f"Validation failed ({len(issues)} error(s)). Run `vd validate`.")
    target = next((c.target for c in dept.project.channels if c.adapter == "slack"), None)
    if target is None:
        _fail("project.yaml has no Slack channel. Add this to it:\nchannels:\n  - adapter: slack\n    target: manager")
    if missing := [name for name in (BOT_TOKEN, APP_TOKEN) if not os.environ.get(name)]:
        _fail(
            f"Set {' and '.join(missing)}. If there is no Slack app yet, create it here and install it in your workspace:\n\n"
            f"{create_app_url()}\n\n"
            f"{BOT_TOKEN} is on its page 'Install App' (xoxb-...). For {APP_TOKEN} (xapp-...), generate an app-level token "
            "with the scope connections:write on 'Basic Information'."
        )
    managers = [name for name, spec in dept.agents.items() if spec.is_manager]

    async def main() -> None:
        names = Names(dept.project.project)
        backend = await _connect(nats_url, database, names)
        try:
            channel, client = await connect(backend, dept.project, managers, target, os.environ[BOT_TOKEN], os.environ[APP_TOKEN])
        except SlackApiError as e:
            await backend.close()
            _fail(f"Slack refused a token ({e.response['error']}). Check {BOT_TOKEN} (xoxb-...) and {APP_TOKEN} (xapp-...).")
        typer.echo(f"Connected to Slack. New requests go to {target}. Ctrl-C to stop.")
        delivering = asyncio.gather(channel.deliver_forever(), channel.follow_forever())
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, delivering.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await delivering
        await client.close()
        await backend.close()

    asyncio.run(main())


@app.command()
def review(
    what: str = typer.Argument(help="The address of a pull request, open or merged, or the folder of a repo."),
    base: str = typer.Option("main", help="For a folder: what its current commit is compared with."),
    max_usd: float = typer.Option(None, min=0, help="The most it may cost, at API prices. Default: the reviewer's max_budget_usd."),
    path: Path = PathArg,
) -> None:
    """Review one change as the reviewer would (R40), and print the result. Nothing is posted.

    It runs as the department's reviewer, if it has one. For a private repo, GH_TOKEN has to hold a token that can read it."""
    from .github import GitHubError
    from .harness.claude import ClaudeHarness
    from .reviewer.review.asking import ReviewFailed
    from .reviewer.trial import reviewer_of, try_review

    try:
        asyncio.run(try_review(what, base, reviewer_of(path.resolve()), max_usd, ClaudeHarness(), typer.echo))
    except (GitHubError, GitError, ReviewFailed, OSError) as e:
        _fail(str(e))


@app.command("github-token")
def github_token(
    to: Path = typer.Option(None, resolve_path=True, help="File to keep the token in. Give containers its folder, read-only."),
    to_secret: str = typer.Option(None, help="In a cluster instead: the Kubernetes secret to keep the token in. The chart does this."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
) -> None:
    """Work as a GitHub App (R54): keep a fresh one-hour token for the project's repos in one place, until stopped. With github_org it also
    creates the repos that managers ask for (R52)."""
    from .backends.nats import answer_forever
    from .cluster import ClusterSecret
    from .github import github_name
    from .github_app import APP_ID, APP_KEY, App, GitHubAppError, answer_new_repo, create_context_repo, renew_forever, write_token

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if missing := [name for name in (APP_ID, APP_KEY) if not os.environ.get(name)]:
        _fail(f"Set {' and '.join(missing)}: the GitHub App's ID, and a private key made on the App's page.")
    if (to is None) == (to_secret is None):
        _fail("Say where to keep the token: --to a file, or --to-secret in a cluster.")
    place = to or ClusterSecret(to_secret)
    try:
        project = load_project(path.resolve())
    except ConfigError as e:
        _fail(str(e))
    org, repos = project.github_org, [name for repo in project.repos if (name := github_name(repo.url))]
    if not repos and not org:
        _fail("project.yaml has no repo on GitHub.")
    github_app = App(os.environ[APP_ID], os.environ[APP_KEY])

    async def main() -> None:
        try:
            if to:
                to.parent.mkdir(parents=True, exist_ok=True)
            await write_token(github_app, repos, place, org=org)
        except (GitHubAppError, OSError) as e:
            _fail(str(e))
        covered = f"what the App is installed on in github.com/{org}" if org else ", ".join(repos)
        typer.echo(f"The token for {covered} is in {to or f'the secret {to_secret}'}, and is replaced every half hour. Ctrl-C to stop.")
        renewing = renew_forever(github_app, repos, place, org=org)
        if not org:
            return await renewing
        if project.context_repo not in {repo.name for repo in project.repos}:
            try:
                if await create_context_repo(github_app, org, project.context_repo):
                    typer.echo(f"Created the private repo {project.context_repo} for the agents' plans.")
                    await write_token(github_app, repos, place, org=org)
            except (GitHubAppError, OSError) as e:
                typer.echo(f"VD cannot create repos in github.com/{org}: {e}", err=True)
        answer = partial(answer_new_repo, app=github_app, org=org, to=place)
        await asyncio.gather(renewing, answer_forever(nats_url, Names(project.project).new_repos, answer))

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())


@app.command()
def status(
    request: str = typer.Argument(None, help="Show every run of this request, however old. Default: what is open or finished lately."),
    path: Path = PathArg,
    nats_url: str = NatsOpt,
    database: str = DatabaseOpt,
) -> None:
    """Show who is working on what, how it went and what it cost (R36)."""
    from .channels.status import render, render_request

    async def main() -> None:
        _, _, backend = await _bus(path.resolve(), nats_url, database)
        overview = await backend.records.overview(request)
        await backend.close()
        if request and not overview.requests:
            _fail(f"There is no request {request!r}. `vd status` lists the recent ones.")
        typer.echo(render_request(overview) if request else render(overview))

    asyncio.run(main())


@app.command()
def watch(
    path: list[Path] = typer.Option([Path(".")], "--path", "-p", help="Department folder (repeatable, to watch several projects)."),
    database: str = DatabaseOpt,
    port: int = typer.Option(4280, help="The page's port on this machine."),
    name: list[str] = typer.Option(None, help="Also answer to this address, when a private network passes the page on (repeatable)."),
) -> None:
    """Show the agents at work on a live web page (R36). It only looks: nothing on it changes the work."""
    from .channels.watch import serve
    from .records.postgres import RecordsUnavailable, open_records

    async def main() -> None:
        deadline = asyncio.get_running_loop().time() + _seconds("VD_NATS_WAIT")
        projects = {}
        for folder in path:
            try:
                project = load_project(folder.resolve()).project
                while project not in projects:
                    try:
                        projects[project] = await open_records(database, Names(project).schema, only_look=True)
                    except RecordsUnavailable:
                        if asyncio.get_running_loop().time() > deadline:
                            raise
                        await asyncio.sleep(2)
            except (ConfigError, RecordsUnavailable) as e:
                _fail(str(e))
        try:
            server = await serve(projects, port, name or ())
        except OSError as e:
            _fail(f"Cannot use port {port}: {e.strerror or e}. Pick another one with --port.")
        typer.echo(f"Open http://localhost:{port} to watch the department. Ctrl-C to stop.")
        async with server:
            await server.serve_forever()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())


@app.command("dev-server")
def dev_server(
    port: int = typer.Option(4222, help="NATS port."),
    database_port: int = typer.Option(DATABASE_PORT, help="Postgres port."),
    store: Path = typer.Option(Path(".vdept/nats"), help="JetStream storage folder. Postgres gets the folder `postgres` next to it."),
) -> None:
    """Start NATS and Postgres on this machine, for local runs. Postgres comes from this machine or, if it has none, from Docker."""
    binary = shutil.which("nats-server")
    if binary is None:
        _fail("nats-server is not installed. Install it with `pip install nats-server-bin`, or run NATS in Docker.")
    store.mkdir(parents=True, exist_ok=True)
    records = store.parent / "postgres"
    try:
        postgres = start_postgres(records, database_port)
    except (NoPostgres, subprocess.CalledProcessError) as e:
        _fail(str(e))
    try:
        if not asyncio.run(wait_until_ready(postgres, database_port)):
            _fail(f"Postgres did not start. Its log is {records.with_suffix('.log')}.")
        typer.echo(f"Postgres on {local_url(database_port)} (log: {records.with_suffix('.log')}).")
        typer.echo(f"NATS with JetStream on nats://localhost:{port} (storage: {store}). Ctrl-C to stop both.")
        # NATS has no password here, and whoever reaches it can give work to agents that have a shell.
        subprocess.run([binary, "-js", "-a", "127.0.0.1", "-p", str(port), "-sd", str(store)], check=False)
    except KeyboardInterrupt:
        pass
    finally:
        stop_postgres(postgres)


if __name__ == "__main__":
    app()

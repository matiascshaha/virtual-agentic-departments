// Draws what /data says. The address says what: all projects (nothing), one project's requests as swarms (project/<name>) or
// everyone at work in it as a wall (project/<name>/wall), one request as a stream over time (its id), or one agent's work
// beside its team (its id).
// Text from the records is always escaped: agents and strangers wrote it.
"use strict";

const EVERY = 1000; // milliseconds between two looks at the records
const CROWD = 10; // more agents than this do not fit around a circle with their names, so they go in rows
const ROW = 28;
const LINES = 40; // of the chosen agent's work
const SWARMS = 6; // finished requests fill a project up to this many swarms, the others are rows
const LINE = 58; // the height of a row
const BRIEF = 6; // rows in the box of a project
const LIST = 260; // how wide the team is beside the wall
const AT_WORK = ["work", "review"];
const NEEDS_YOU = ["ask", "merge"];
const $ = (id) => document.getElementById(id);
const esc = (text) => String(text).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const money = (agents) => `$${agents.reduce((sum, agent) => sum + agent.cost, 0).toFixed(2)}`;
const short = (text) => { const line = text.replace(/\.$/, ""); return line.length > 80 ? `${line.slice(0, 77)}...` : line; };
const clock = (at) => new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

let data = null;
let failures = 0; // looks that failed in a row
let received = 0; // when the last answer came, on this page's clock
let works = {}; // agent id to its newest work, line by line, for the agents on the wall
let pulses = []; // messages on their way: {from, to, start}
let seen = null; // ids of the messages that were there before
let timer = 0;
const at = {}; // agent id to where it is drawn now
const elements = {}; // key to element

const now = () => data.now + (performance.now() - received) / 1000;
const everyone = (project) => data.requests.filter((r) => !project || r.project === project).flatMap((request) => request.agents);
const swarmOf = (project) => `project/${encodeURIComponent(project)}`;

// The requests of a project that get a swarm: every open one with a team, then the newest finished ones with a team.
function swarms(project) {
  const mine = data.requests.filter((r) => r.project === project && r.agents.length > 1), open = mine.filter((r) => !r.is_done).reverse();
  return [...open, ...mine.filter((r) => r.is_done).slice(0, Math.max(0, SWARMS - open.length))];
}

// The other requests are rows, because a single agent makes no swarm. The open ones come first.
function singles(project) {
  const drawn = swarms(project), left = data.requests.filter((r) => r.project === project && !drawn.includes(r));
  return [...left.filter((r) => !r.is_done), ...left.filter((r) => r.is_done)];
}

// What the address asks for. What is gone shows all projects.
function view() {
  const id = location.hash.slice(1), request = data.requests.find((r) => r.id === id || r.agents.some((agent) => agent.id === id));
  if (request) {
    const agent = request.agents.find((one) => one.id === id);
    return { kind: agent ? "agent" : "stream", project: request.project, request, agent };
  }
  for (const { name } of data.projects)
    if (id === swarmOf(name) || id === `${swarmOf(name)}/wall`) return { kind: id === swarmOf(name) ? "swarm" : "wall", project: name };
  return { kind: "home" };
}

// Who has a tile, the chosen agent first. The others keep their order, so that a tile stays where it is.
function onWall({ kind, project, request, agent }) {
  if (kind !== "wall" && kind !== "agent") return [];
  const busy = (one) => [...AT_WORK, "ask", "fail"].includes(one.state);
  return kind === "wall" ? everyone(project).filter(busy) : [agent, ...request.agents.filter((one) => one !== agent && busy(one))];
}

async function look() {
  try {
    const answer = await fetch("/data");
    if (!answer.ok) throw new Error(answer.status);
    const latest = await answer.json();
    if (data && data.version !== latest.version) return location.reload(); // VD was updated while this page was open
    data = latest;
    data.requests = data.projects.flatMap(({ name, requests }) => requests.map((request) => ({ ...request, project: name })));
    received = performance.now();
    const messages = data.requests.flatMap((request) => request.messages);
    if (seen) for (const m of messages) if (!seen.has(m.id)) pulses.push({ from: m.from, to: m.to, start: received });
    seen = new Set(messages.map((m) => m.id));
    const ids = onWall(view()).map((agent) => `agent=${encodeURIComponent(agent.id)}`);
    if (ids.length) {
      const work = await fetch(`/work?${ids.join("&")}`);
      if (!work.ok) throw new Error(work.status);
      works = await work.json();
    }
    failures = 0;
  } catch {
    failures += 1;
  }
  clearTimeout(timer);
  timer = setTimeout(look, EVERY);
}

const team = (request, id) => request.agents.filter((agent) => agent.manager === id);
const isCrowd = (request) => request.agents.length > CROWD;

// The agents without a team of their own.
function ends(request, agent) {
  const under = team(request, agent.id);
  return under.length ? under.flatMap((one) => ends(request, one)) : [agent];
}

// Swarm: a small team sits around its manager, a crowd in rows beside it.
function swarm(project, width, screen) {
  const open = swarms(project), single = singles(project), edge = width < 700 ? 16 : 28, room = screen - single.length * LINE;
  const targets = {}, titles = [], lines = [];
  const columns = Math.max(1, Math.min(Math.floor(width / 420), Math.ceil(Math.sqrt(open.length))));
  const rows = [];
  for (const request of open) {
    const last = rows.at(-1);
    if (last && last.length < columns && !isCrowd(request) && !isCrowd(last[0])) last.push(request);
    else rows.push([request]);
  }
  const weight = (request) => Math.min(6, 2 + request.agents.length * 0.6);
  const heights = rows.map((row) => Math.max(...row.map((request) => (isCrowd(request) ? inRows(request, width, 0, {}) : 250 + request.agents.length * 14))));
  const spare = Math.min(120, Math.max(0, room - heights.reduce((a, b) => a + b, 0)) / Math.max(1, rows.length)); // more would tear a title from its agents
  let top = 0;
  rows.forEach((row, i) => {
    const height = heights[i] + spare, total = row.reduce((sum, request) => sum + weight(request), 0);
    let left = 0;
    for (const request of row) {
      const cell = (width * weight(request)) / total;
      titles.push({ request, x: left + cell / 2, y: top + 8, width: cell - 2 * edge });
      if (isCrowd(request)) inRows(request, width, top, targets);
      else {
        const wide = Math.max(60, Math.min(cell / 2 - 115, 100 + request.agents.length * 28));
        around(request, left + cell / 2, top + (height + 52) / 2, wide, Math.min((height - 52) / 2 - 72, 80 + request.agents.length * 25), targets);
      }
      left += cell;
    }
    top += height;
  });
  lines.push(...links(open));
  pulses = pulses.filter((pulse) => performance.now() - pulse.start < 2000);
  for (const pulse of pulses) {
    const from = at[pulse.from], to = at[pulse.to], part = (performance.now() - pulse.start) / 2000;
    if (!from || !to || !targets[pulse.from] || !targets[pulse.to]) continue;
    const k = part * part * (3 - 2 * part);
    lines.push(`<path d="M${from}L${to}" stroke="var(--work)" stroke-width="1.5" stroke-dasharray="2 6"/>`);
    lines.push(`<circle r="5" cx="${from[0] + (to[0] - from[0]) * k}" cy="${from[1] + (to[1] - from[1]) * k}" fill="var(--ink)"/>`);
  }
  const start = top + (top && single.length ? 16 : 0);
  const singleRows = single.map((request, i) => ({ request, x: edge, y: start + i * LINE, width: width - 2 * edge }));
  return { targets, titles, lines, rows: singleRows, ticks: [], height: Math.max(start + single.length * LINE, screen) };
}

function links(requests) {
  return requests.flatMap((request) => request.agents).filter((agent) => at[agent.manager] && at[agent.id]).map((agent) => {
    const works = AT_WORK.includes(agent.state);
    return `<path d="M${at[agent.manager]}L${at[agent.id]}" stroke="var(--${works ? "work" : "line"})" stroke-width="${works ? 2 : 1.5}"/>`;
  });
}

// All projects: a box for each, with small swarms and the newest rows inside.
function home(width) {
  const targets = {}, titles = [], boxes = [], lined = [], columns = width < 760 || data.projects.length === 1 ? 1 : 2, gap = 14;
  const wide = (width - gap * (columns - 1)) / columns, across = Math.max(1, Math.min(4, Math.floor((wide - 28) / 200)));
  const down = ({ name }) => Math.ceil(swarms(name).length / Math.min(across, swarms(name).length || 1));
  const rows = [];
  for (let i = 0; i < data.projects.length; i += columns) rows.push(data.projects.slice(i, i + columns));
  const high = 170, listed = ({ name }) => singles(name).slice(0, BRIEF);
  const tall = (project) => 84 + down(project) * high + listed(project).length * LINE + (down(project) + listed(project).length ? 14 : 0);
  let top = 0;
  rows.forEach((row) => {
    const height = Math.max(...row.map(tall));
    row.forEach((project, k) => {
      const left = k * (wide + gap), requests = swarms(project.name), cells = Math.min(across, requests.length || 1);
      const cell = (wide - 28) / cells;
      boxes.push({ project, x: left, y: top, width: wide, height });
      requests.forEach((request, n) => {
        const x = left + 14 + (n % cells) * cell + cell / 2, y = top + 84 + Math.floor(n / cells) * high;
        titles.push({ request, x, y, width: cell - 20 });
        around(request, x, y + 24 + (high - 24) / 2, Math.min(cell / 2 - 24, 110), Math.min((high - 24) / 2 - 18, 62), targets, 13);
      });
      listed(project).forEach((request, n) => lined.push({ request, x: left + 18, y: top + 84 + down(project) * high + n * LINE, width: wide - 36 }));
    });
    top += height + gap;
  });
  return { targets, titles, boxes, rows: lined, lines: links(data.projects.flatMap(({ name }) => swarms(name))), ticks: [], height: top };
}

// ``size`` is how big the dot of an agent is.
function around(request, x, y, wide, high, targets, size = 26) {
  const first = request.agents.find((agent) => !agent.manager);
  if (!first) return;
  const depth = (agent) => 1 + Math.max(0, ...team(request, agent.id).map(depth));
  const leaves = ends(request, first).filter((agent) => agent !== first), n = leaves.length, levels = depth(first) - 1;
  const angle = {};
  leaves.forEach((agent, i) => { angle[agent.id] = n === 1 ? 0 : (i / n) * 2 * Math.PI + (n === 2 ? 0 : Math.PI / n) - (n % 2 ? Math.PI / 2 : 0); });
  targets[first.id] = { x, y, side: "below", size: size * 1.4, first: n > 0 };
  const spread = (agent, level) => {
    for (const under of team(request, agent.id)) {
      const angles = ends(request, under).map((leaf) => angle[leaf.id]);
      const middle = Math.atan2(angles.reduce((s, a) => s + Math.sin(a), 0), angles.reduce((s, a) => s + Math.cos(a), 0));
      const far = team(request, under.id).length ? level / levels : 1;
      const target = { x: x + Math.cos(middle) * wide * far, y: y + Math.sin(middle) * high * far, size };
      target.side = target.y < targets[agent.id].y - 24 ? "above" : "below";
      targets[under.id] = target;
      spread(under, level + 1);
    }
  };
  spread(first, 1);
}

// Returns the height it needs. The first manager is in the middle, with half of the agents on each side, or on the left of a small screen.
function inRows(request, width, top, targets) {
  const first = request.agents.find((agent) => !agent.manager);
  if (!first) return 0;
  const small = width < 700, sides = [{ rows: 0, way: 1, agents: [] }];
  if (!small) sides.push({ rows: 0, way: -1, agents: [] });
  for (const agent of team(request, first.id)) {
    const side = sides.reduce((a, b) => (b.rows < a.rows ? b : a));
    side.agents.push(agent);
    side.rows += ends(request, agent).length;
  }
  const longest = Math.max(...sides.map((side) => side.rows)), middle = small ? 30 : width / 2, start = top + 84;
  targets[first.id] = { x: middle, y: start + (longest * ROW) / 2, side: "below", size: 36, first: true };
  for (const side of sides) {
    let row = (longest - side.rows) / 2;
    const step = small ? 62 : Math.min(150, width / 9);
    const set = (agent, level) => {
      const under = team(request, agent.id), x = middle + side.way * step * level;
      if (under.length) {
        const from = row;
        under.forEach((one) => set(one, level + 1));
        targets[agent.id] = { x, y: start + ((from + row) / 2) * ROW, side: "below", size: 22, brief: true };
      } else targets[agent.id] = { x, y: start + (row++ + 0.5) * ROW, side: side.way > 0 ? "right" : "left", size: 18, brief: small };
    };
    side.agents.forEach((agent) => set(agent, 1));
  }
  return 84 + longest * ROW + 40;
}

// The team of the chosen agent, as a list that says who reports to whom.
function list(request, small) {
  const top = small && !$("wall").hidden ? $("wall").offsetHeight + 20 : 0; // below the work on a small screen
  const targets = {}, lines = [], step = request.agents.length > CROWD || small ? 34 : 48;
  let row = 0;
  const add = (agent, level) => {
    targets[agent.id] = { x: 14 + level * 20, y: top + 80 + row++ * step, side: "right", size: 18, brief: step === 34, list: true };
    for (const under of team(request, agent.id)) add(under, level + 1);
  };
  request.agents.filter((agent) => !agent.manager).forEach((agent) => add(agent, 0));
  for (const agent of request.agents) {
    const from = at[agent.manager], to = at[agent.id], works = AT_WORK.includes(agent.state);
    if (from && to) lines.push(`<path d="M${from}V${to[1]}H${to[0]}" stroke="var(--${works ? "work" : "line"})" stroke-width="${works ? 2 : 1.5}"/>`);
  }
  return { targets, titles: [{ request, x: 0, y: top + 8, width: LIST - 20, left: true }], lines, ticks: [], height: top + 80 + row * step };
}

// Stream: one lane for each agent, its runs drawn over time. A long time in which nobody ran is cut short.
function stream(request, width, room) {
  const lines = [], ticks = [], targets = {}, small = width < 700;
  const order = [], add = (agent) => { order.push(agent); request.agents.filter((a) => a.manager === agent.id).forEach(add); };
  request.agents.filter((agent) => !agent.manager).forEach(add);
  const runs = {};
  for (const agent of order)
    runs[agent.id] = agent.runs.map((run, i) => ({ ...run, end: run.end ?? (run.result === "working" ? now() : agent.runs[i + 1]?.start ?? run.start) }));
  const all = Object.values(runs).flat().sort((a, b) => a.start - b.start);
  const left = small ? 16 : 28, right = width - (small ? 140 : 330), lane = Math.max(26, Math.min(38, (room - 60) / Math.max(1, order.length)));
  if (!all.length) all.push({ start: now(), end: now() });
  const scale = timescale(all, request.is_done ? 0 : now(), left, right);
  for (const gap of scale.gaps) {
    if (gap.x > left + 85 && gap.x < right - 25) ticks.push({ x: gap.x, y: 8, middle: true, text: span(gap.seconds) }); // else it covers the first or the last time
    lines.push(`<path d="M${gap.x} 30V${40 + order.length * lane}" stroke="var(--line)" stroke-dasharray="2 5"/>`);
  }
  ticks.push({ x: left, y: 8, text: clock(all[0].start) }, { x: right, y: 8, text: request.is_done ? "Done" : "Now" });
  lines.push(`<path d="M${right} 30V${40 + order.length * lane}" stroke="var(--line)"/>`);
  const y = {};
  order.forEach((agent, i) => { y[agent.id] = 48 + i * lane; });
  for (const agent of order) {
    const mine = runs[agent.id], row = y[agent.id], from = y[agent.manager] ?? row, bend = 12;
    const start = mine.length ? scale.x(mine[0].start) : right - bend, last = mine.length ? scale.x(mine.at(-1).end) : right;
    const end = agent.state === "done" ? Math.min(last, right) : right;
    if (from !== row) lines.push(`<path d="M${start - bend} ${from}C${start} ${from} ${start - bend} ${row} ${start} ${row}" stroke="var(--line)" stroke-width="2"/>`);
    lines.push(`<path d="M${start} ${row}H${end}" stroke="var(--line)" stroke-width="2"/>`);
    if (from !== row && agent.state === "done" && end + bend <= right)
      lines.push(`<path d="M${end} ${row}C${end + bend} ${row} ${end} ${from} ${end + bend} ${from}" stroke="var(--line)" stroke-width="2"/>`);
    for (const run of mine.toSorted((a, b) => a.is_review - b.is_review)) {
      const a = scale.x(run.start), b = Math.max(a + 3, scale.x(run.end)), bad = ["failed", "crashed"].includes(run.result);
      if (run.is_review) lines.push(`<path d="M${a} ${row}H${b}" stroke="var(--bg)" stroke-width="9"/>`); // it can happen during a run
      lines.push(`<path d="M${a} ${row}H${b}" stroke="var(--${bad ? "you" : "work"})" stroke-width="${run.is_review ? 3 : 7}"${run.is_review ? ' stroke-dasharray="3 4"' : ""}/>`);
    }
    targets[agent.id] = { x: end, y: row, side: "right", size: 14 };
  }
  for (const m of request.messages)
    if (y[m.from] !== undefined && y[m.to] !== undefined)
      lines.push(`<path d="M${scale.x(m.at)} ${y[m.from]}V${y[m.to]}" stroke="var(--ink)" stroke-width="1.5" stroke-dasharray="2 5"/>`);
  return { targets, titles: [], lines, ticks, height: Math.max(room, 70 + order.length * lane) };
}

function timescale(runs, until, left, right) {
  const busy = [];
  for (const { start, end } of runs) {
    if (busy.length && start <= busy.at(-1)[1]) busy.at(-1)[1] = Math.max(busy.at(-1)[1], end);
    else busy.push([start, end]);
  }
  if (until > busy.at(-1)[1]) busy.push([until, until]);
  const longest = Math.max(20, busy.reduce((sum, [start, end]) => sum + end - start, 0) * 0.08);
  const points = [[busy[0][0], 0]], cuts = [];
  busy.forEach(([start, end], i) => {
    if (i) {
      const quiet = start - busy[i - 1][1], before = points.at(-1)[1], shown = Math.min(quiet, longest);
      if (quiet > longest * 2) cuts.push({ middle: before + shown / 2, seconds: quiet });
      points.push([start, before + shown]);
    }
    points.push([end, points.at(-1)[1] + end - start]);
  });
  const total = points.at(-1)[1] || 1, pixel = (length) => left + ((right - left) * length) / total;
  const x = (time) => {
    const i = points.findIndex(([t]) => t >= time);
    if (i < 0) return right;
    if (i === 0) return left;
    const [[t0, l0], [t1, l1]] = [points[i - 1], points[i]];
    return pixel(t1 > t0 ? l0 + ((l1 - l0) * (time - t0)) / (t1 - t0) : l1);
  };
  return { x, gaps: cuts.map((cut) => ({ x: pixel(cut.middle), seconds: cut.seconds })) };
}

const span = (seconds) => (seconds < 3600 ? `${Math.round(seconds / 60)} min` : seconds < 172800 ? `${Math.round(seconds / 3600)} h` : `${Math.round(seconds / 86400)} days`);

const ago = (seconds) => (seconds < 60 ? "now" : `${span(seconds)} ago`);

function element(key, tag, used) {
  used.add(key);
  if (!elements[key]) $("items").append((elements[key] = document.createElement(tag)));
  return elements[key];
}

function write(node, html) {
  if (node.written !== html) node.innerHTML = node.written = html;
}

let before = 0, drawnFor = null; // the time and the address of the last drawing
function draw(time) {
  requestAnimationFrame(draw);
  const lost = failures > 2; // one that fails now and then is not worth a word
  if (lost || !data) {
    if (lost) write($("sub"), "Cannot read VD's records. Trying again.");
    if (!data) return;
  }
  const seeing = view(), { kind, project, request, agent: chosen } = seeing, stage = $("stage"), isStream = kind === "stream";
  const moved = drawnFor !== location.hash, step = isStream || !drawnFor ? 1 : 1 - Math.exp(-Math.min(0.1, (time - before) / 1000) * 5);
  before = time;
  drawnFor = location.hash;
  if (moved) stage.style.height = "";
  const width = stage.clientWidth, small = width < 700, room = Math.max(420, innerHeight - stage.offsetTop - 20);
  const none = { targets: {}, titles: [], lines: [], ticks: [], height: 0 };
  const picture = { home: () => home(width), swarm: () => swarm(project, width, room), stream: () => stream(request, width, room), agent: () => list(request, small), wall: () => none }[kind]();
  const tall = wall(seeing, width, small);
  const used = new Set();
  stage.className = kind;
  stage.style.flex = "none";
  stage.style.height = `${Math.max(picture.height, tall)}px`;

  for (const { project: { name, requests }, x, y, width: wide, height } of picture.boxes ?? []) {
    const box = element(`project ${name}`, "button", used), agents = everyone(name), needs = agents.filter((agent) => NEEDS_YOU.includes(agent.state)).length;
    const open = requests.filter((r) => !r.is_done).length, working = agents.filter((agent) => AT_WORK.includes(agent.state)).length;
    box.className = `project${needs ? " needs" : ""}`;
    box.dataset.project = name;
    box.style.cssText = `transform: translate(${x}px, ${y}px); width: ${wide}px; height: ${height}px`;
    const says = working ? `${count(working, "agent")} working on ${count(open, "open request")}` : open ? `Nobody is working, ${count(open, "open request")}` : requests.length ? "Everything is done" : "Nothing has been asked in the last 7 days";
    write(box, `<b>${esc(name)}</b><small>${says}${needs ? `, <span>${needs} ${needs === 1 ? "needs" : "need"} you</span>` : ""}</small>`);
  }
  for (const { request: r, x, y, width: wide } of picture.rows ?? []) {
    const row = element(`row ${r.id}`, "button", used), first = r.agents.find((agent) => !agent.manager);
    if (!first) continue;
    const last = Math.max(...first.runs.map((run) => run.end ?? run.start));
    row.className = `row ${first.state}`;
    row.dataset.request = r.agents.length > 1 ? r.id : first.id;
    row.tabIndex = kind === "home" ? -1 : 0;
    row.style.cssText = `transform: translate(${x}px, ${y}px); width: ${wide}px`;
    write(row, `<i></i><span><b>${esc(r.text)}</b><small>${esc(first.doing.replaceAll("**", "")) || "Done"}</small></span><small>${first.runs.length ? `${ago(now() - last)}<br>` : ""}${money(r.agents)}</small>`);
  }
  for (const agent of everyone()) {
    const target = picture.targets[agent.id];
    if (!target) { delete at[agent.id]; continue; }
    const p = (at[agent.id] ??= at[agent.manager] && !isStream ? [...at[agent.manager]] : [target.x, target.y]);
    [target.x, target.y].forEach((goal, i) => { p[i] = isStream || Math.abs(goal - p[i]) < 0.3 ? goal : p[i] + (goal - p[i]) * step; });
    const node = element(agent.id, "button", used), name = `<span>${esc(agent.name)}</span>`;
    const says = agent.state !== "done" && !target.brief && !(isStream && small) ? `<small>${esc(agent.doing)}</small>` : "";
    node.className = `node ${agent.state} ${target.side}${agent === chosen ? " chosen" : ""}`;
    node.dataset.agent = agent.id;
    node.tabIndex = kind === "home" ? -1 : 0;
    node.style.transform = `translate(${p[0]}px,${p[1]}px)`;
    node.style.setProperty("--size", `${target.size}px`);
    node.style.setProperty("--room", `${(target.side === "left" ? target.x : (target.list && !small ? LIST : width) - target.x) - 24}px`);
    node.setAttribute("aria-label", `${agent.name}: ${agent.doing || agent.state}`);
    const hide = target.first && ["idle", "wait"].includes(agent.state);
    write(node, `<span class="hit"><i></i></span>${hide ? "" : `<span class="label">${target.first && says ? says : name + says}</span>`}`);
  }
  for (const { request: r, x, y, width: wide, left } of picture.titles) {
    const title = element(`title ${r.id}`, "button", used), working = r.agents.filter((agent) => AT_WORK.includes(agent.state)).length;
    title.className = "title";
    title.dataset.request = r.id;
    title.tabIndex = kind === "home" ? -1 : 0;
    title.style.maxWidth = `${wide}px`;
    title.style.transform = `translate(${x}px,${y}px)${left ? "" : " translateX(-50%)"}`;
    title.style.textAlign = left ? "left" : "";
    write(title, `${esc(r.text)}<small>${r.is_done ? "Done" : `${count(working, "agent")} working`}, ${money(r.agents)}</small>`);
  }
  picture.ticks.forEach((tick, i) => {
    const node = element(`tick ${i}`, "span", used);
    node.className = "tick";
    node.style.transform = `translate(${tick.x}px,${tick.y}px)${tick.middle ? " translateX(-50%)" : ""}`;
    write(node, esc(tick.text));
  });
  for (const key of Object.keys(elements)) if (!used.has(key)) { elements[key].remove(); delete elements[key]; }
  write($("lines"), picture.lines.join(""));
  words(seeing, lost);
}

function words({ kind, project, request, agent: chosen }, lost) {
  const agents = kind === "stream" ? request.agents : everyone(project);
  const working = agents.filter((agent) => AT_WORK.includes(agent.state)).length;
  const asks = agents.filter((agent) => agent.state === "ask").length, merges = agents.filter((agent) => agent.state === "merge").length;
  const parts = [
    asks && `<button data-next="ask">${asks} ${asks === 1 ? "needs" : "need"} your answer</button>`,
    merges && `<button data-next="merge">${count(merges, "pull request")} to merge</button>`,
  ].filter(Boolean);
  const mine = data.requests.filter((r) => r.project === project);
  write($("now"), [`${working ? count(working, "agent") : "No agents"} working`, ...parts].join(", "));
  write($("views"), kind === "home" ? "" : [["swarm", "Swarm", ""], ["wall", "Wall", "/wall"]].map(([name, text, end]) => `<button data-go="${esc(swarmOf(project) + end)}" aria-pressed="${kind === name || (kind === "agent" && name === "wall")}">${text}</button>`).join(""));
  if (!lost) {
    const path = kind === "home" ? ["All projects"] : [`<button data-go="">All projects</button>`, kind === "swarm" ? esc(project) : `<button data-go="${esc(swarmOf(project))}">${esc(project)}</button>`];
    if (request) path.push(chosen ? `<button data-request="${esc(request.id)}">${esc(short(request.text))}</button>` : `${esc(short(request.text))} &nbsp;${money(request.agents)}`);
    if (chosen) path.push(esc(chosen.name));
    write($("sub"), path.join(" / "));
  }
  const nobody = kind === "wall" && !$("wall").childElementCount, nothing = kind === "swarm" && !mine.length;
  write($("quiet"), nobody ? "Nobody is at work right now." : nothing ? 'Nothing has been asked in the last 7 days. Send a request with <b>vd ask "..."</b>' : "");
}

// The wall: a tile for each agent at work, or a big one for the chosen agent with its team's beside it. Returns its height.
function wall(seeing, width, small) {
  const box = $("wall"), { kind, request, agent: chosen } = seeing, agents = kind === "agent" && small ? [chosen] : onWall(seeing);
  box.hidden = kind !== "wall" && kind !== "agent";
  if (box.hidden) return 0;
  const left = chosen && !small ? LIST : 0, wide = width - left, columns = small ? 1 : wide < 620 ? 2 : wide < 1300 ? 3 : 4;
  const others = agents.length - 1, rows = chosen && columns === 3 && others > 2 && others < 5 ? others : 2;
  box.style.left = `${left}px`;
  box.style.gridTemplateColumns = `repeat(${columns}, minmax(0, 1fr))`;
  const tiles = new Map([...box.children].map((tile) => [tile.dataset.agent, tile]));
  agents.forEach((agent, i) => {
    let tile = tiles.get(agent.id);
    if (!tile) {
      tile = document.createElement("article");
      tile.dataset.agent = agent.id;
      tile.innerHTML = '<div class="about"></div><div class="log"></div><div class="news"></div>';
    }
    tiles.delete(agent.id);
    if (box.children[i] !== tile) box.insertBefore(tile, box.children[i] ?? null);
    const isBig = agent === chosen, [about, log, news] = tile.children;
    tile.className = `tile ${agent.state}${isBig ? " big" : ""}`;
    tile.style.gridArea = isBig ? `span ${rows} / span ${Math.min(2, columns)}` : "";
    write(about, isBig ? aboutChosen(agent) : `<button>${esc(agent.name)}</button> <small>${esc(agent.doing)}</small>`);
    write(log, (works[agent.id] ?? []).slice(isBig ? -LINES : -9).map(([what, text]) => `<div class="${what}">${esc(text) || " "}</div>`).join("") || `<div class="task">Task: ${esc(agent.task)}</div>`);
    write(news, isBig ? newsOf(request, agent) : "");
  });
  for (const tile of tiles.values()) tile.remove();
  return Math.max(box.offsetHeight, 60);
}

function aboutChosen(agent) {
  const link = /^https:\/\//.test(agent.pull ?? "") ? `<p><a href="${esc(agent.pull)}" target="_blank" rel="noreferrer">Open the pull request</a></p>` : "";
  const reply = agent.state === "ask" ? `<p>Answer in a terminal:</p><code>vd reply --to ${esc(agent.id)} "..."</code>` : "";
  return `<h2>${esc(agent.name)}</h2><p>${esc(agent.doing)}</p>${reply}${link}<small>${count(agent.runs.length, "run")}, ${money([agent])}</small>`;
}

function newsOf(request, agent) {
  const failed = agent.runs.filter((run) => run.error).slice(-2).map((run) => ({ at: run.start, text: run.error }));
  const who = (id) => everyone().find((one) => one.id === id)?.name ?? (id === "person" ? "You" : id);
  const said = request.messages.filter((m) => [m.from, m.to].includes(agent.id) && m.text !== agent.doing).slice(-3).map((m) => ({ at: m.at, text: `${who(m.from)} to ${who(m.to)}: ${m.text}` }));
  return [...failed, ...said].sort((a, b) => a.at - b.at).map((item) => `<div><time>${clock(item.at)}</time>${esc(item.text)}</div>`).join("");
}

const go = (id) => { location.hash = id; };

document.addEventListener("click", (event) => {
  const on = (name) => event.target.closest(`[data-${name}]`)?.dataset[name];
  if (event.target.closest("a, code")) return;
  if (on("go") !== undefined) go(on("go"));
  else if (on("project")) go(swarmOf(on("project")));
  else if (on("request")) go(on("request"));
  else if (on("next")) next(on("next"));
  else if (on("agent") && !event.target.closest(".big")) go(on("agent"));
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape" && data) go(["home", "swarm"].includes(view().kind) ? "" : swarmOf(view().project)); });
addEventListener("hashchange", () => { scrollTo(0, 0); look(); });

// Opens the next agent that needs the person, among those that the page shows now.
function next(state) {
  const { kind, project, request, agent: chosen } = view(), agents = (kind === "stream" ? request.agents : everyone(project)).filter((agent) => agent.state === state);
  if (agents.length) go(agents[(agents.indexOf(chosen) + 1) % agents.length].id);
}

look();
requestAnimationFrame(draw);

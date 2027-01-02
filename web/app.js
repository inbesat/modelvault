"use strict";

// Everything from a repo is added as text, never as HTML.
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== "string") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const byId = (id) => document.getElementById(id);
const view = byId("view");

// The same page runs in two places: on 127.0.0.1, opened by `web`, and on the owner's website, where a
// small ModelVault program on the visitor's computer does the work (mv_connect.py).
const SITE = !["127.0.0.1", "localhost"].includes(location.hostname);
const PC = SITE ? "http://127.0.0.1:8391" : "";

function takeToken() {
  if (SITE) {
    try {
      const saved = localStorage.getItem("code") || "";
      return /^[A-Za-z0-9_-]{43}$/.test(saved) ? saved : "";
    } catch { return ""; }
  }
  const found = location.hash.match(/^#token=([\w-]+)$/);
  if (found) {
    sessionStorage.setItem("token", found[1]);
    history.replaceState(null, "", "#/");
  }
  return sessionStorage.getItem("token") || "";
}
let token = takeToken();

class Problem extends Error {}
class NotConnected extends Problem {
  constructor(message, reason = "unreachable") {
    super(message);
    this.reason = reason;
  }
}

async function api(path, body, timeout = 0) {
  const options = { headers: { "X-ModelVault-Token": token } };
  const controller = timeout ? new AbortController() : null;
  if (controller) options.signal = controller.signal;
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let reply, data;
  const alarm = controller && setTimeout(() => controller.abort(), timeout);
  try {
    // Tells the browser the address is this computer, so it can ask the visitor instead of blocking it.
    if (SITE) options.targetAddressSpace = "loopback";
    reply = await fetch(PC + path, options);
    data = await reply.json();
  } catch {
    if (controller?.signal.aborted) {
      if (SITE) throw new NotConnected("This PC took too long to respond.", "timeout");
      throw new Problem("The local page took too long to respond. Try again.");
    }
    if (reply) throw new Problem("Unexpected reply from the helper. Check that ModelVault is running on this PC.");
    if (SITE) throw new NotConnected(body
      ? "The PC didn't confirm this action. Reconnect and check Transfers before trying again."
      : "The browser couldn't reach ModelVault on this PC.");
    throw new Problem("ModelVault isn't running. Start it again in the terminal with: python modelvault.py web");
  } finally {
    clearTimeout(alarm);
  }
  if (SITE && (reply.status === 401 || (reply.status === 403 && !body))) {
    throw new NotConnected("ModelVault answered. This browser still needs approval on the PC.", "approval");
  }
  if (SITE && reply.status === 404 && data.error === "Nothing here.") {
    throw new Problem("ModelVault on this PC is too old for this. Choose Disconnect, then download and open the newest setup file.");
  }
  if (!reply.ok) throw new Problem(data.error);
  return data;
}

function human(n) {
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (n < 1000) return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
    n /= 1000;
  }
  return `${n.toFixed(2)} TB`;
}

const when = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const modelLink = (id) => `#/model?id=${id}`;
const addLink = (link) => `#/add?link=${encodeURIComponent(link)}`;

// The one address a command prints that is meant to be opened: the invite link of the storage group.
function withInvite(text) {
  return text.split(/(https:\/\/t\.me\/\+[\w-]+)/).map((bit, i) =>
    (i % 2 ? h("a", { href: bit, target: "_blank", rel: "noopener noreferrer" }, bit) : bit));
}

const STATUS = {
  verified: ["Verified", "good"],
  stored: ["Stored, not verified yet", ""],
  incomplete: ["Unfinished", "warn"],
  damaged: ["Damaged", "bad"],
};
const ORIGINAL = {
  live: ["Original still online", ""],
  changed: ["Original has changed", "warn"],
  gone: ["Original gone or private", "warn"],
};

function strip(m, tall) {
  const stored = m.parts.reduce((a, b) => a + b, 0);
  const label = m.status === "incomplete"
    ? `${human(stored)} of ${human(m.size)} is in Telegram so far`
    : `${count(m.parts.length, "part", "parts")} in Telegram`;
  // Joining neighbours keeps very large models readable.
  const group = Math.ceil(m.parts.length / 60) || 1;
  const cells = [];
  for (let i = 0; i < m.parts.length; i += group) {
    const cell = h("i");
    cell.style.flexGrow = m.parts.slice(i, i + group).reduce((a, b) => a + b, 0);
    cells.push(cell);
  }
  if (m.size > stored) {
    const cell = h("i", { class: "missing" });
    cell.style.flexGrow = m.size - stored;
    cells.push(cell);
  }
  return h("div", { class: `strip ${m.status}${tall ? " tall" : ""}`, role: "img", "aria-label": label, title: label }, cells);
}

function word([text, kind]) {
  return h("span", { class: kind }, text);
}

function facts(m) {
  return h("p", { class: "facts", "data-model": String(m.id) },
    word(STATUS[m.status]),
    m.original && word(ORIGINAL[m.original.kind]),
    m.copies.length > 0 && h("span", {}, count(m.copies.length, "second copy", "second copies")),
    m.important && h("span", {}, "Marked important"));
}

// ---------------------------------------------------------------- running command

let job = null;
let dismissed = false;
let timer = 0;
let onTick = null;     // set by a page that follows the transfers itself

// Whether buttons have to wait. ModelVault 1.3.0 had no queue, so it refused a second command.
const mustWait = () => !can("queue") && Boolean(job && job.state === "running");

function timeLeft(p) {
  if (p.unit === "items" || !Number.isFinite(p.speed) || p.speed <= 0 || p.done >= p.total) return "";
  const speed = ` · ${human(p.speed)}/s`;
  if (!Number.isFinite(p.left) || p.left <= 0 || p.speed < 20000) return speed;
  const minutes = Math.ceil(p.left / 60);
  const left = minutes < 90 ? `${minutes} min` : `${(minutes / 60).toFixed(1)} hours`;
  return `${speed} · about ${left} left`;
}

function percentOf(p) {
  return p?.total > 0 ? Math.max(0, Math.min(100, 100 * p.done / p.total)) : 0;
}

function numbers(p, live = true) {
  const quantity = p.unit === "items" ? `${p.done} of ${p.total} items` : `${human(p.done)} of ${human(p.total)}`;
  const stage = [p.label, p.stage].filter(Boolean).join(" · ");
  return `${stage ? stage + " · " : ""}${percentOf(p).toFixed(1)}% · ${quantity}${live ? timeLeft(p) : ""}`;
}

// Stands beside buttons that wait for the running command. `own` is the title of the command those buttons start.
function busyNote(own) {
  const note = h("p", { class: "busy", "data-own": own, "data-queue": can("queue") && "1" });
  tellBusy(note);
  return note;
}

function tellBusy(note) {
  note.hidden = !job || job.state !== "running";
  if (note.hidden) return;
  const p = job.progress;
  note.textContent = job.title === note.dataset.own
    ? (p ? `Uploading: ${numbers(p)}. Keep this PC on and awake.` : "Starting the upload...")
    : `Busy now: ${job.title}${p ? `, ${numbers(p)}` : ""}. ModelVault does one thing at a time, ${note.dataset.queue
      ? "so anything you start now waits its turn." : "so wait for this to finish or stop it at the bottom of the page."}`;
}

function uploadedOf(m) {
  return typeof m.uploaded === "number" ? m.uploaded : (m.parts || []).reduce((a, b) => a + b, 0);
}

function lastProgressText(p) {
  if (!p || !p.total) return "";
  return "Last reported · " + numbers(p, false);
}

let jobRetry = null;     // { key: "id:state", label: "Resume Upload" | "Try again" | null }

function retryButtonLabel(action, state) {
  if (["archive", "continue"].includes(action)) return "Resume Upload";
  return ["cancelled", "interrupted"].includes(state) ? "Resume" : "Try again";
}

function showJob() {
  const box = byId("job");
  const listed = can("queue") && location.hash.startsWith("#/transfers");      // that page shows it already
  if (listed && job && job.state !== "running") dismissed = true;
  box.hidden = !job || dismissed || listed;
  if (box.hidden) return;
  const running = job.state === "running";
  const stopping = running && Boolean(job.stopping);
  const key = `${job.id}:${job.state}`;
  let retryLabel = null;
  if (!running && job.resumable !== undefined) {
    const canResumeDirect = ["archive", "continue"].includes(job.action) && Number.isInteger(job.model_id);
    if (job.resumable && (can("queue") || canResumeDirect)) {
      retryLabel = retryButtonLabel(job.action, job.state === "stopped" ? "cancelled" : job.state);
    }
  } else if (!running && jobRetry && jobRetry.key === key) {
    retryLabel = jobRetry.label;
  }
  const p = job.progress;
  const percent = job.state === "done" ? 100 : p && p.total ? Math.min(100, (100 * p.done) / p.total) : 0;
  byId("job-title").textContent = job.title;
  byId("job-queue").hidden = !can("queue");
  const stopBtn = byId("job-stop");
  stopBtn.hidden = !running;
  stopBtn.disabled = stopping;
  const retry = byId("job-retry");
  retry.hidden = !retryLabel;
  if (retryLabel) retry.textContent = retryLabel;
  byId("job-close").hidden = running;
  byId("job-bar").hidden = !p;
  byId("job-bar").setAttribute("aria-valuenow", percent.toFixed(0));
  byId("job-fill").style.width = `${percent}%`;
  byId("job-numbers").textContent = !p ? "" : running ? numbers(p) : job.state === "done" ? "" : lastProgressText(p);
  const state = byId("job-state");
  const text = stopping ? "Stopping..." : running ? (p ? "" : "Working...") :
    { done: job.message || "Finished.", stopped: job.message || "Stopped. Finished parts are kept.", failed: job.message }[job.state];
  if (state.textContent !== text) state.replaceChildren(...withInvite(text || ""));
  state.className = job.state === "failed" ? "bad" : stopping ? "warn" : "";
  byId("job-details").hidden = job.log.length === 0;
  byId("job-log").textContent = job.log.join("\n");
}

async function checkJobRetry() {
  if (!can("queue") || !job || !["stopped", "failed"].includes(job.state) || job.resumable !== undefined) {
    jobRetry = null;
    return;
  }
  const key = `${job.id}:${job.state}`;
  if (jobRetry && jobRetry.key === key) return;
  jobRetry = { key, label: null };
  try {
    const row = await api(`/api/queue/job?id=${job.id}`);
    if (!job || `${job.id}:${job.state}` !== key) return;
    jobRetry = {
      key,
      label: mayRetry(row) ? retryButtonLabel(row.action, row.state) : null,
    };
  } catch {
    if (job && `${job.id}:${job.state}` === key) jobRetry = { key, label: null };
  }
  showJob();
}

// Drawing the page again would throw away what someone is choosing or typing.
const filling = () => /^#\/(add|pc)/.test(location.hash) || view.querySelector("[data-unsaved]")
  || (view.contains(document.activeElement) && document.activeElement.matches("input, select"));

let poll = 0;
async function followJob() {
  if (!connected) return;
  const mine = ++poll;
  clearTimeout(timer);
  const before = job && job.state;
  const number = job && job.id;
  try {
    let result;
    try {
      result = await api("/api/job", undefined, 8000);
    } catch (e) {
      if (!(e instanceof NotConnected) || e.reason === "approval") throw e;
      await pause(1200);
      if (mine !== poll) return;
      result = await api("/api/job", undefined, 8000);
    }
    if (mine !== poll) return;
    job = result.job;
    if (job && number !== job.id) dismissed = false;
    showJob();
    checkJobRetry();
  } catch (e) {
    if (mine !== poll) return;
    if (SITE && e instanceof NotConnected) return lost(e);
    if (before === "running") {
      byId("job-state").textContent = e.message;
      byId("job-numbers").textContent = "";
    }
  }
  if (!connected) return;
  if (onTick) await onTick();
  else if (before === "running" && (job?.state !== "running" || job.id !== number) && !filling()) render(false);
  if (mine !== poll || !connected) return;
  if (job?.state === "running" || onTick) timer = setTimeout(followJob, job?.state === "running" ? 1000 : 3500);
  for (const b of document.querySelectorAll("[data-starts]")) {
    b.disabled = b.dataset.pending === "1" || b.dataset.off === "1" || mustWait();
  }
  for (const note of document.querySelectorAll(".busy")) tellBusy(note);
}

async function start(body, errorBox, waiting) {
  errorBox.replaceChildren(...(waiting ? [h("p", {}, waiting)] : []));
  try {
    const { id } = await api("/api/jobs", body);
    dismissed = false;
    await followJob();
    const waits = can("queue") && job && (job.id !== id || job.state === "stopped");
    errorBox.replaceChildren(...(waits ? [h("p", {}, "Added to ", h("a", { href: "#/transfers" }, "Transfers"),
      job.state === "stopped" ? ", which are on hold." : ". Check the queue for its position.")] : []));
  } catch (e) {
    if (e instanceof NotConnected) return lost(e);
    errorBox.replaceChildren(h("p", { class: "bad" }, e.message));
  }
}

function starter(text, body, errorBox, main, waiting) {
  return h("button", { type: "button", class: main && "main", "data-starts": "1",
    disabled: mustWait(),
    onclick: async (event) => {
      const button = event.currentTarget;
      button.dataset.pending = "1";
      button.disabled = true;
      try { await start(typeof body === "function" ? body() : body, errorBox, waiting); }
      finally {
        delete button.dataset.pending;
        button.disabled = button.dataset.off === "1" || mustWait();
      }
    } }, text);
}

function downloader(m, errorBox, main) {
  const button = starter(main ? `Download ${human(m.size)} to this PC` : "Download", { action: "restore", id: m.id }, errorBox, main,
    "ModelVault is asking you on this PC. Choose Yes there to start the download.");
  if (!main) button.setAttribute("aria-label", `Download ${m.repo} to this PC`);
  return button;
}

byId("job-stop").addEventListener("click", async (e) => {
  e.target.disabled = true;
  byId("job-state").textContent = "Stopping...";
  try {
    if (can("queue") && job) await api("/api/queue/cancel", { id: job.id });
    else await api("/api/job/stop", {});
  } catch (problem) {
    byId("job-state").textContent = problem.message;
    e.target.disabled = false;
  }
  followJob();
});

byId("job-retry").addEventListener("click", async (e) => {
  if (!job) return;
  const button = e.target;
  const state = byId("job-state");
  button.disabled = true;
  state.className = "";
  state.textContent = SITE ? "If this needs your yes, ModelVault is asking on this PC." : "Starting...";
  try {
    if (["archive", "continue"].includes(job.action) && Number.isInteger(job.model_id)) {
      await api("/api/jobs", { action: "continue", id: job.model_id });
    } else {
      await api("/api/queue/retry", { id: job.id });
    }
    dismissed = false;
    jobRetry = null;
    await followJob();
  } catch (problem) {
    state.className = "bad";
    state.textContent = problem.message;
  } finally {
    button.disabled = false;
  }
});

byId("job-close").addEventListener("click", () => {
  dismissed = true;
  showJob();
  view.focus();
});

// ---------------------------------------------------------------- connecting the website to this PC

let connected = !SITE;
let features = [];     // what the ModelVault on this PC can do. Versions before Sync don't say.
const can = (feature) => !SITE || features.includes(feature);
const onFind = () => location.hash.startsWith("#/find");

function showConnection() {
  byId("connection").hidden = !SITE || !connected;
  document.querySelector("nav a").textContent = connected ? "Vault" : "Connect to PC";
  for (const el of document.querySelectorAll("nav [data-needs]")) el.hidden = !connected || !can(el.dataset.needs);
  if (SITE) {
    byId("connection-state").textContent = connected ? "This PC is connected" : "";
    byId("about").textContent = "Models go from Hugging Face through your PC to your Telegram channel, never through this website. "
      + "Keep the PC on and awake until a transfer finishes. You can close this page.";
  }
}

const themeSelect = byId("theme-select");
function applyTheme(choice) {
  const value = ["light", "dark"].includes(choice) ? choice : "system";
  if (value === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", value);
  if (themeSelect) themeSelect.value = value;
}
if (themeSelect) {
  try { applyTheme(localStorage.getItem("theme")); } catch { applyTheme("system"); }
  themeSelect.addEventListener("change", (e) => {
    const value = e.target.value;
    applyTheme(value);
    try { localStorage.setItem("theme", value); } catch {}
  });
}

function lost(problem = null) {
  if (!connected) return;
  ++attempt;
  ++poll;
  clearTimeout(timer);
  connectionProblem = problem;
  connected = false;
  job = null;
  onTick = null;
  showJob();
  showShelves([], "");
  showConnection();
  if (!onFind()) render(true);      // searching works without the PC, so leave the results there
}

let connectionProblem = null;

async function tryConnection(mine = attempt, timeout = 6000) {
  if (!token) return false;
  let vault;
  try {
    vault = await api("/api/vault", undefined, timeout);
    if (!Array.isArray(vault?.models)) throw new Problem("Unexpected response. Check the helper on this PC.");
  } catch (e) {
    if (mine === attempt) connectionProblem = e;
    return false;
  }
  if (mine !== attempt) return false;
  features = vault.features || [];
  connectionProblem = null;
  connected = true;
  showConnection();
  followJob();
  return true;
}

// The path a model takes. The gaps close when this PC is connected.
function route(state) {
  const words = { off: "This PC isn't connected", waiting: "Connecting to this PC", on: "This PC is connected" }[state];
  return h("div", { class: `route ${state}`, role: "img", "aria-label": `Hugging Face to this PC to your Telegram channel. ${words}.` },
    h("span", {}, "Hugging Face"), h("i"), h("strong", {}, "This PC"), h("i"), h("span", {}, "Your Telegram channel"));
}

const DOWNLOAD = "https://github.com/inbesat/modelvault/releases/latest/download/ModelVault-Setup.exe";

function firstTime() {
  return h("section", {}, h("h2", {}, "First time on this PC?"),
    h("p", {}, "A website can't run anything on your PC by itself, so install ModelVault here once. It's for Windows 10 and 11."),
    h("div", { class: "next" }, h("a", { class: "button plain", href: DOWNLOAD }, "Download ModelVault for Windows"),
      h("p", { class: "muted" }, "17 MB, from GitHub")),
    h("ol", { class: "steps" },
      h("li", {}, "Open the downloaded file and follow it to the end. If Windows says it protected your PC, choose ", h("strong", {}, "More info"),
        ", then ", h("strong", {}, "Run anyway"), ". Windows shows this because the file isn't signed."),
      h("li", {}, "A page opens where you log in to Telegram and choose your channel."),
      h("li", {}, "Come back here and click ", h("strong", {}, "Connect to PC"), ".")));
}

const pause = (ms) => new Promise((done) => setTimeout(done, ms));
let attempt = 0;

async function connect(draw) {
  const mine = ++attempt;
  if (!token) {
    const random = crypto.getRandomValues(new Uint8Array(32));
    token = btoa(String.fromCharCode(...random)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
    try { localStorage.setItem("code", token); } catch { /* Keep this tab connected in memory. */ }
  }
  connectionProblem = null;
  draw("waiting");
  try {
    location.href = `modelvault://connect?code=${token}`;
  } catch {
    connectionProblem = new Problem("The browser blocked opening ModelVault. Allow this page to open the Windows app.");
    draw("failed");
    return;
  }
  const end = Date.now() + 90_000;
  while (Date.now() < end && mine === attempt) {
    await pause(1000);
    const remaining = end - Date.now();
    if (mine !== attempt || remaining <= 0) break;
    if (await tryConnection(mine, Math.min(8000, remaining))) {
      render(true);
      return;
    }
    if (mine !== attempt) return;
    if (!(connectionProblem instanceof NotConnected)) break;
    draw("waiting", Math.ceil((end - Date.now()) / 1000));
  }
  if (mine === attempt) draw("failed");
}

function connectPage() {
  const wanted = location.hash.startsWith("#/add?") && new URLSearchParams(location.hash.slice(6)).get("link");
  const box = h("div");
  const status = h("div", { role: "status" });
  const button = h("button", { type: "button", class: "main big", onclick: () => connect(draw) });

  const cancel = h("button", { type: "button", onclick: () => {
    ++attempt;
    connectionProblem = null;
    draw("off");
  } }, "Stop waiting");
  const countdown = h("span", { class: "muted", "aria-hidden": "true" });
  let previous;
  function draw(state, seconds = 90) {
    const waiting = state === "waiting";
    const reason = connectionProblem?.reason;
    countdown.textContent = waiting ? `Checking for up to ${Math.max(0, seconds)}s` : "";
    const key = state + reason;
    if (key === previous) return;
    previous = key;
    box.replaceChildren(route(waiting ? "waiting" : "off"));
    button.textContent = state === "failed" ? "Try connecting again" : "Connect to PC";
    button.hidden = waiting;
    cancel.hidden = !waiting;
    if (state === "off") {
      status.replaceChildren(h("p", {}, wanted ? `Connect to continue choosing files for ${wanted}.` :
        "Open the Windows app to use this PC for transfers."));
      return;
    }
    const approval = reason === "approval";
    const heading = waiting ? (approval ? "Waiting for browser approval" : "Waiting for ModelVault on this PC")
      : connectionProblem?.message || "This PC didn't answer in time.";
    status.replaceChildren(h("strong", {}, heading),
      h("p", {}, approval ? "Check the ModelVault window on this PC. Approve only if you started this connection."
        : "Choose Open ModelVault in the browser. Check the Windows taskbar for a permission window."),
      !approval ? h("p", {}, "If asked, allow this site to reach apps on this device. If you declined, check site permissions and try again.") : "",
      waiting || approval ? "" : h("p", {}, "If nothing opens, check the Windows installation below. If the app reports a startup problem, follow its instructions."));
  }
  draw(connectionProblem ? "failed" : "off");
  return [h("h1", {}, "Connect this PC to your vault"),
    h("p", { class: "muted intro" }, "Your models travel straight from Hugging Face through your own Windows computer into Telegram. Nothing passes through this website."),
    h("div", { class: "connect-panel" }, box, h("div", {}, status,
      h("div", { class: "actions" }, button, cancel, countdown))), firstTime()];
}

byId("disconnect").addEventListener("click", async () => {
  try {
    await api("/api/disconnect", {});
    lost();
  } catch (e) {
    if (e instanceof NotConnected) lost();
    else byId("connection-state").textContent = e.message;
  }
});

// ---------------------------------------------------------------- the vault's shelves

const SHELVES = [["", "All models"], ["verified", "Verified"], ["stored", "Not verified yet"], ["damaged", "Damaged"],
  ["incomplete", "Unfinished"], ["public", "Public"], ["lost", "Original gone or changed"],
  ["important", "Marked important"]];
// The same names as in mv_categories.py. A model can be on its own shelf and on the uncensored one.
const CATEGORIES = [["chat", "Chat"], ["coding", "Coding"], ["vision", "Vision"], ["image", "Image and video"], ["audio", "Audio"],
  ["embeddings", "Embeddings"], ["other", "Other"]];
const KINDS = [...CATEGORIES, ["uncensored", "Uncensored"], ["none", "Not sorted yet"]];
const nameOf = (list, key) => list.find(([k]) => k === key)?.[1];
let published = new Set();     // numbers of the models that anyone can download

function onShelf(m, shelf) {
  if (shelf === "public") return published.has(m.id);
  if (shelf === "lost") return ["gone", "changed"].includes(m.original?.kind);
  if (shelf === "important") return m.important;
  return !shelf || m.status === shelf;
}

function ofKind(m, kind) {
  if (kind === "uncensored") return m.uncensored;
  return !kind || (m.category || "none") === kind;
}

function vaultLink(shelf, kind) {
  const query = new URLSearchParams({ ...(shelf && { show: shelf }), ...(kind && { category: kind }) }).toString();
  return query ? `#/?${query}` : "#/";
}

const shelfLink = (shelf, kind, name) => h("a", { href: vaultLink(shelf, kind), "data-shelf": shelf, "data-kind": kind },
  h("span", {}, name), h("span", { class: "count" }));
const kindLinks = KINDS.map(([kind, name]) => shelfLink("", kind, name));
const kindHeading = h("span", { class: "nav-group" }, "Categories");
const shelfLinks = [...SHELVES.map(([shelf, name]) => shelfLink(shelf, "", name)), ...kindLinks];
byId("shelves").append(...shelfLinks.filter((link) => !kindLinks.includes(link)), kindHeading, ...kindLinks);

// Empty shelves stay away, except the one being looked at.
function showShelves(models, open, openKind = "") {
  byId("shelves").hidden = !connected || models.length === 0;
  kindHeading.hidden = !can("categories");
  for (const link of shelfLinks) {
    const { shelf, kind } = link.dataset;
    const size = models.filter((m) => onShelf(m, shelf) && ofKind(m, kind)).length;
    const current = shelf === open && kind === openKind;
    link.hidden = (size === 0 && !current) || (kind !== "" && !can("categories"));
    link.querySelector(".count").textContent = size;
    if (current) link.setAttribute("aria-current", "true");
    else link.removeAttribute("aria-current");
  }
}

// Every page but the vault itself, which counts its own list.
function countShelves() {
  const mine = latest;
  api("/api/vault").then((v) => { if (mine === latest) showShelves(v.models, null, null); }).catch(() => null);
}

// ---------------------------------------------------------------- choosing a category

// Starts with the choice that was made, or else ModelVault's guess. Without either, the person has to choose.
function categoryPicker(id, now, changed) {
  const box = select(id, "Category", [...(now.category ? [] : [["", "Choose one"]]), ...CATEGORIES], now.category || "");
  const list = box.querySelector("select");
  const free = h("input", { type: "checkbox", id: `${id}-uncensored`, checked: now.uncensored });
  for (const control of [list, free]) control.addEventListener("change", () => { box.dataset.unsaved = "1"; changed(); });
  return { nodes: [box, h("label", { class: "tick", for: free.id }, free, "Uncensored")],
    value: () => ({ category: list.value || null, uncensored: free.checked }) };
}

async function saveCategory(m, value) {
  await api("/api/category", { id: m.id, ...value });
  followJob();
}

// Not sorted yet: each one starts with the guess, and nothing is saved until someone agrees.
function sorter(models) {
  const seen = new Set();
  const first = models.filter((m) => !m.category && !seen.has(m.repo) && seen.add(m.repo));
  const problem = h("div", { role: "alert" });
  const all = h("button", { type: "button", class: "main" }, "Save all of these");
  const pickers = first.map((m) => categoryPicker(`sort-${m.id}`, m.suggested || {}, update));
  function update() { all.disabled = pickers.every((p) => !p.value().category); }
  all.addEventListener("click", async () => {
    all.disabled = true;
    try {
      for (const [i, m] of first.entries()) if (pickers[i].value().category) await saveCategory(m, pickers[i].value());
      if (pickers.every((p) => p.value().category)) location.hash = "#/";
      else render(false);
    } catch (e) {
      if (e instanceof NotConnected) return lost(e);
      problem.replaceChildren(h("p", { class: "bad" }, e.message));
      update();
    }
  });
  update();
  return h("section", {}, h("p", {}, "ModelVault filled in what it could tell from Hugging Face. Check them, change what is wrong, then save."),
    h("ul", { class: "sorting" }, first.map((m, i) => h("li", {}, h("a", { href: modelLink(m.id) }, m.repo), h("div", { class: "row" }, pickers[i].nodes)))),
    h("div", { class: "actions" }, all), problem);
}

function categorySection(m, saved) {
  const status = h("p", { class: "muted", role: "status" });
  const save = h("button", { type: "button", onclick: async () => {
    save.disabled = true;
    try {
      const value = picker.value();
      await saveCategory(m, value);
      Object.assign(m, value);
      saved();
      delete picker.nodes[0].dataset.unsaved;
      status.textContent = "Saved.";
    } catch (e) {
      if (e instanceof NotConnected) return lost(e);
      status.textContent = e.message;
      save.disabled = false;
    }
  } }, "Save category");
  const update = () => {
    const now = picker.value();
    save.disabled = !now.category || (now.category === m.category && now.uncensored === m.uncensored);
    status.textContent = "";
  };
  const picker = categoryPicker("category", m.category ? m : m.suggested || {}, update);
  update();
  status.textContent = m.category ? "" : "Nobody chose this yet. It is what ModelVault would pick.";
  return h("section", {}, h("h2", {}, "Category"), picker.nodes, h("div", { class: "actions" }, save), status,
    h("p", { class: "muted" }, "Files stay in the Telegram topic they were first stored in."));
}

// ---------------------------------------------------------------- pages

function linkForm() {
  const input = h("input", { type: "text", id: "link", name: "link", autocomplete: "off", spellcheck: "false",
    placeholder: "https://huggingface.co/owner/model-name", required: true });
  return h("form", { class: "row", onsubmit: (e) => {
    e.preventDefault();
    location.hash = addLink(input.value.trim());
  } },
  h("div", { class: "field wide" }, h("label", { for: "link" }, "Hugging Face link"), input),
  h("button", { class: "main", type: "submit" }, "Show versions"));
}

function telegramNote(state) {
  const message = state === "no_login" ? "The PC is connected, but its Telegram login is missing."
    : state === "unreadable" ? "ModelVault couldn't read the Telegram settings on this PC."
    : "Telegram isn't connected on this PC yet.";
  const status = h("p", { role: "status" });
  const button = h("button", { type: "button", class: "main", onclick: async () => {
    try {
      await api("/api/setup", {});
      status.textContent = "A setup page is opening in your browser. Come back here when it says Telegram is connected.";
      const back = () => {
        if (document.hidden) return;
        document.removeEventListener("visibilitychange", back);
        if (status.isConnected) render(false);
      };
      document.addEventListener("visibilitychange", back);
    } catch (e) {
      status.textContent = e.message;
    }
  } }, "Connect Telegram");
  return h("div", { class: "note" }, h("p", {}, h("strong", {}, message)),
    h("div", { class: "next" }, button, h("button", { type: "button", onclick: () => render(true) }, "Check again"), status));
}

function updateNote() {
  return h("div", { class: "note" }, h("p", {}, h("strong", {}, features.includes("sync")
    ? "Update ModelVault on this PC for a transfer list, health checks and saved model details."
    : "Update ModelVault on this PC to sync and download models.")),
    h("p", {}, "Click Disconnect, then open the new setup file. It keeps your Telegram login and your list of models."),
    h("a", { class: "button plain", href: DOWNLOAD }, "Download the update"));
}

// Both kept while looking at a model and coming back.
let vaultWords = "";
let vaultOrder = "new";
let vaultFormat = "";

function overview(models) {
  const s = vaultStats(models);
  const metric = (name, value, shelf, hint, kind = "") => h("a", {
    href: shelf ? `#/?show=${shelf}` : "#/", class: "metric " + kind,
  }, h("span", {}, name), h("strong", {}, value), h("small", {}, hint));
  const ratio = s.total ? Math.round(100 * s.verified / s.total) : 0;
  const notices = [
    s.damaged && ["damaged", `${s.damaged} damaged`],
    s.changed && ["lost", `${s.changed} with changed or unavailable originals`],
  ].filter(Boolean);
  return h("div", { class: "overview" },
    h("div", { class: "metrics" },
      metric("Archive size", human(s.bytes), "", "Stored + verified", "primary"),
      metric("Verified", s.verified, "verified", `${ratio}% of all archives`),
      metric("Awaiting checks", s.stored, "stored", "Stored, unverified"),
      metric("Unfinished", s.incomplete, "incomplete", "Resume uploads")),
    notices.length > 0 && h("div", { class: "attention" }, h("strong", {}, "Review"),
      notices.map(([key, text]) => h("a", { href: `#/?show=${key}` }, text))));
}

function tags(values) {
  return h("div", { class: "tags" }, values.filter(Boolean).map(text => h("span", {}, text)));
}

function weightFacts(data, info = {}) {
  const formats = data.formats || [];
  return [...formats, ...(data.quantizations || []),
    ...(formats.includes("Safetensors") ? info.precision || [] : [])];
}
const ORDERS = {
  new: ["Newest first", (a, b) => b.id - a.id], name: ["Name", (a, b) => a.repo.localeCompare(b.repo)],
  size: ["Largest first", (a, b) => b.size - a.size],
  checked: ["Longest unchecked first", (a, b) => (a.verified_at || "").localeCompare(b.verified_at || "")],
};

function vaultRow(m) {
  const problem = h("div", { role: "alert" });
  const weights = m.weights || [];
  const unfinished = m.status === "incomplete";
  const uploaded = uploadedOf(m);
  const actions = [];
  if (unfinished) actions.push(starter("Resume Upload", { action: "continue", id: m.id }, problem, true));
  else if (SITE && features.includes("download")) actions.push(downloader(m, problem));
  const row = h("li", { class: "model" },
    h("div", { class: "title" }, h("h2", {}, h("a", { href: modelLink(m.id) }, m.repo)),
      tags([nameOf(CATEGORIES, m.category), m.uncensored && "Uncensored", m.family || m.architecture, m.parameters && `${brief.format(m.parameters)} params`, ...weightFacts(m),
        m.context && `${whole.format(m.context)} context`, m.license]),
      h("p", { class: "muted file" }, m.commit.slice(0, 10), " · ", when(m.created),
        weights.length > 0 && ` · ${count(weights.length, "weight file", "weight files")}`)),
    h("span", { class: "weight" }, human(m.size)), strip(m), facts(m),
    actions.length > 0 && h("div", { class: "actions" }, actions), problem);
  if (unfinished) row.querySelector(".facts").append(h("span", { class: "muted" }, `${human(uploaded)} of ${human(m.size)} uploaded`));
  return row;
}

async function vaultPage(query) {
  const viewId = latest;
  published = new Set();
  const show = SHELVES.some(([shelf]) => shelf === query.get("show")) ? query.get("show") : "";
  const kind = can("categories") && KINDS.some(([key]) => key === query.get("category")) ? query.get("category") : "";
  const v = await api("/api/vault");
  const saved = new Set(v.models.map((m) => m.repo));
  const wanted = Object.keys(v.marks).filter((repo) => !saved.has(repo));
  const errors = h("div", { role: "alert" });
  const canSync = can("sync");
  const formats = [...new Set(v.models.flatMap(m => m.formats || []))].sort();
  if (!formats.includes(vaultFormat)) vaultFormat = "";
  const format = select("vault-format", "Format", [["", "All formats"], ...formats.map(f => [f, f])], vaultFormat);
  format.addEventListener("change", e => { vaultFormat = e.target.value; fill(); });
  const shelf = select("vault-status", "Collection", SHELVES.filter(([key]) => key !== "public" || canPublish()), show);
  shelf.addEventListener("change", e => { location.hash = vaultLink(e.target.value, kind); });
  const kinds = select("vault-category", "Category", [["", "All categories"], ...KINDS], kind);
  kinds.addEventListener("change", e => { location.hash = vaultLink(show, e.target.value); });
  const rows = new Map();
  let limit = 30;
  const more = h("button", { type: "button", onclick: () => { limit += 30; fill(false); } }, "Show more");
  const reset = h("button", { type: "button", onclick: () => {
    words.value = vaultWords = vaultFormat = "";
    format.querySelector("select").value = "";
    if (show || kind) location.hash = "#/";
    else fill();
  } }, "Clear filters");
  const order = select("vault-order", "Order", Object.entries(ORDERS).map(([key, [name]]) => [key, name]), vaultOrder);
  order.addEventListener("change", (e) => { vaultOrder = e.target.value; fill(); });
  const list = h("ul", { class: "models" });
  const status = h("p", { class: "muted", role: "status" });
  const words = h("input", { type: "search", id: "vault-words", autocomplete: "off", spellcheck: "false", value: vaultWords,
    placeholder: "Name, format, licence or file", oninput: () => { vaultWords = words.value; fill(); } });

  function fill(resetLimit = true) {
    if (resetLimit) limit = 30;
    const typed = vaultWords.toLowerCase().split(/\s+/).filter(Boolean);
    const found = v.models.filter(m => onShelf(m, show) && ofKind(m, kind) && matchesArchive(m, typed, vaultFormat))
      .sort(ORDERS[vaultOrder][1]);
    list.replaceChildren(...found.slice(0, limit).map(m => {
      if (!rows.has(m.id)) {
        const node = vaultRow(m);
        if (published.has(m.id)) node.querySelector(".facts").append(word(["Public", "good"]));
        rows.set(m.id, node);
      }
      return rows.get(m.id);
    }));
    list.hidden = !found.length;
    more.hidden = found.length <= limit;
    reset.hidden = !typed.length && !vaultFormat && !show && !kind;
    status.textContent = found.length ? `Showing ${list.children.length} of ${count(found.length, "archive", "archives")}`
      : "No matching archives. Try another collection or clear your filters.";
  }

  // Asked separately, because GitHub can be slow and the vault should show without it.
  async function markPublic() {
    const now = await api("/api/publishing").catch(() => null);
    if (!now || viewId !== latest) return;
    published = new Set(now.public);
    for (const [id, node] of rows) if (published.has(id)) node.querySelector(".facts").append(word(["Public", "good"]));
    if (!list.isConnected && !status.isConnected) return;
    showShelves(v.models, show, kind);
    fill(false);
  }
  if (v.models.length > 0 && canPublish()) {
    const asked = markPublic();
    if (show === "public") await asked;
  }
  showShelves(v.models, show, kind);
  fill();
  const total = count(v.models.length, "archive", "archives");
  const unsorted = can("categories") ? new Set(v.models.filter((m) => !m.category).map((m) => m.repo)).size : 0;
  const everything = !show && !kind;
  return [
    h("div", { class: "head" }, h("div", {}, h("h1", {}, kind ? nameOf(KINDS, kind) : "Your vault"),
      !kind && h("p", { class: "muted" }, `${total} across ${count(saved.size, "repository", "repositories")}`)),
      h("div", { class: "tools" }, v.connected && canSync && starter("Sync", { action: "sync" }, errors),
        h("a", { class: "button", href: "#/find" }, "Find models"))),
    errors, kind === "none" && unsorted > 0 && sorter(v.models),
    !kind && v.models.length > 0 && overview(v.models),
    everything && unsorted > 0 && h("div", { class: "note" }, h("p", {}, `${count(unsorted, "model has", "models have")} no category yet. `,
      h("a", { href: "#/?category=none" }, "Sort them"))),
    !kind && h("div", { class: "panel" }, v.connected ? linkForm() : telegramNote(v.telegram_state)),
    !can("queue") && updateNote(),
    v.models.length === 0
      ? h("p", { class: "muted" }, v.connected ? "No models are on this PC's list yet. Paste a link above to store one, or click Sync if another PC already has."
        : "No models are on this PC's list yet.")
      : (kind !== "none" || !unsorted) && [h("div", { class: "filters" }, h("div", { class: "field wide" }, h("label", { for: "vault-words" }, "Search your vault"), words),
          shelf, can("categories") && kinds, formats.length > 0 && format, order),
        h("div", { class: "result-line" }, status, reset), list, more],
    wanted.length > 0 && everything && h("section", {}, h("h2", {}, "Marked important, not stored"),
      h("ul", { class: "plain" }, wanted.map((repo) => h("li", {}, h("a", { href: addLink(repo) }, repo))))),
  ].flat();
}

async function addPage(query) {
  let publishState = { ready: false, repo: "" };
  if (SITE && can("status")) {
    const status = await api("/api/status", undefined, 10000);
    if (status.telegram.state !== "ready") return [h("h1", {}, "Finish Telegram setup"), telegramNote(status.telegram.state)];
    publishState = { ready: Boolean(status.publishing), repo: "" };
  } else if (can("status")) {
    try {
      const status = await api("/api/status", undefined, 10000);
      publishState = { ready: Boolean(status.publishing), repo: "" };
    } catch { /* optional */ }
  }
  if (publishState.ready && can("publish")) {
    try {
      const pub = await api("/api/publishing", undefined, 10000);
      publishState = { ready: Boolean(pub.repo), repo: pub.repo || "" };
    } catch { /* optional */ }
  }
  const info = await api(`/api/inspect?link=${encodeURIComponent(query.get("link") || "")}`);
  const errors = h("div", { role: "alert" });
  const boxes = info.choices.map((c, i) => h("input", { type: "checkbox", id: `pick-${i}`, checked: c.suggested, onchange: update }));
  const total = h("p");
  const check = h("input", { type: "checkbox", id: "then-verify" });
  const publishCheck = h("input", { type: "checkbox", id: "then-publish", disabled: !publishState.ready });
  const button = starter("", () => ({ action: "archive", repo: info.repo, commit: info.commit, then_verify: check.checked,
    then_publish: publishCheck.checked && !publishCheck.disabled,
    picks: info.choices.filter((_, i) => boxes[i].checked).map((c) => c.name), ...(picker && picker.value()) }), errors, true);
  const picker = info.category && categoryPicker("category", info.category, update);

  function update() {
    const picked = info.choices.filter((_, i) => boxes[i].checked);
    const size = info.small.size + picked.reduce((a, c) => a + c.size, 0);
    const none = info.choices.length > 0 && picked.length === 0;
    const unsure = Boolean(picker) && !picker.value().category;
    button.dataset.off = none || unsure ? "1" : "";
    button.disabled = none || unsure || mustWait();
    button.textContent = `Store ${human(size)} in Telegram`;
    const parts = [`${human(size)} to archive · about ${human((check.checked ? 3 : 2) * size)} of internet data for upload${check.checked ? " and verification" : ""}.`];
    if (publishCheck.checked && !publishCheck.disabled) parts.push(publishState.repo ? `After that it will also be made public on GitHub (${publishState.repo}).` : "After that it will also be made public on GitHub.");
    parts.push("Model weights stream through memory.");
    total.textContent = none ? "Choose at least one version." : unsure ? "Choose a category. Hugging Face doesn't say what kind of model this is."
      : parts.join(" ");
  }
  check.addEventListener("change", update);
  publishCheck.addEventListener("change", update);
  update();
  const meta = info.facts || {};
  return [
    h("h1", {}, info.repo),
    tags([meta.architecture, meta.parameters && `${brief.format(meta.parameters)} parameters`,
      meta.context && `${whole.format(meta.context)} tokens`, meta.task?.replaceAll("-", " ")]),
    h("p", { class: "facts" }, h("span", {}, `Licence: ${info.license || "not stated"}`),
      h("span", {}, "Version ", h("span", { class: "hash" }, info.commit.slice(0, 12))),
      info.gated && h("span", { class: "warn" }, "Gated: accept its terms on Hugging Face first")),
    h("div", { class: "split" },
      h("div", { class: "lead" }, h("section", {}, h("h2", {}, "Choose what to store"),
        info.choices.length === 0 ? h("p", {}, "This model only has small files.")
          : h("ul", { class: "choices" }, info.choices.map((c, i) => h("li", {}, h("label", { for: `pick-${i}` }, boxes[i],
            h("span", { class: "what" }, c.name, c.count > 1 && h("span", { class: "muted" }, ` (${c.count} files)`),
              c.suggested && h("span", { class: "good" }, " Suggested"), tags(weightFacts(c, meta))),
            h("span", { class: "size" }, human(c.size)))))),
        h("p", { class: "muted" }, `Always included: ${count(info.small.count, "small file", "small files")}, ${human(info.small.size)}.`))),
      h("div", { class: "side" }, h("section", { class: "panel" }, h("h2", {}, "Store in Telegram"), picker && picker.nodes, total,
        can("queue") && h("label", { class: "tick", for: "then-verify" }, check, "Then check it in full, which downloads it once more"),
        can("publish") && h("label", { class: "tick", for: "then-publish" }, publishCheck,
          publishState.ready ? `Then make it public on GitHub${publishState.repo ? ` (${publishState.repo})` : ""}` : "Then make it public on GitHub (set up public downloads first)"),
        !publishState.ready && can("publish") && h("p", { class: "muted small" }, "Stays in Telegram only until public downloads are set up on this PC."),
        button, errors, busyNote(`Storing ${info.repo}`))),
      h("div", { class: "rest" }, cardSection("Model card on Hugging Face", `repo=${encodeURIComponent(info.repo)}`))),
  ];
}

function cardSection(title, which) {
  const body = h("div");
  const button = h("button", { type: "button", onclick: async () => {
    button.disabled = true;
    body.replaceChildren(h("p", {}, "Reading the model card..."));
    try {
      const card = await api(`/api/card?${which}`);
      body.replaceChildren(...(card.text === null ? [h("p", {}, "There is no model card to read. It may be missing, or the repo may be gone or gated.")]
        : [card.at && h("p", { class: "muted" }, `Saved ${when(card.at)}, from ${card.from === "archive" ? "the stored files" : "Hugging Face"}. It stays readable if the original goes.`),
          h("pre", { tabindex: "0" }, card.text)].filter(Boolean)));
      button.hidden = card.text !== null;
    } catch (e) {
      body.replaceChildren(h("p", { class: "bad" }, e.message));
    }
    button.disabled = false;
  } }, "Read the model card");
  return h("section", {}, h("h2", {}, title), button, body);
}

function nextStep(m, errors) {
  if (SITE && m.status === "damaged") {
    if (can("queue")) {
      return h("div", { class: "note problem" }, h("p", {}, h("strong", {}, "Some parts are missing or damaged in Telegram.")),
        h("p", {}, "Repairing finds them and uploads only those again. It is done on ModelVault's own page."), openPageButton());
    }
    return h("div", { class: "note problem" }, h("p", {}, "Some parts are missing or damaged in Telegram. Repair it in the terminal on this PC:"),
      h("p", {}, h("code", {}, `.venv\\Scripts\\python modelvault.py repair ${m.id}`)));
  }
  const uploaded = uploadedOf(m);
  const [text, body, why] = {
    incomplete: ["Resume Upload", { action: "continue", id: m.id }, `${human(uploaded)} of ${human(m.size)} uploaded. Finished parts are kept, so this carries on from there.`],
    damaged: ["Repair", { action: "repair", id: m.id }, "Finds the bad parts and uploads only those again."],
    stored: ["Verify", { action: "verify", id: m.id }, `Downloads all ${human(m.size)} again and checks every file against its original hash.`],
    verified: ["Verify again", { action: "verify", id: m.id }, `Last verified ${m.verified_at ? when(m.verified_at) : ""}. Verifying downloads all ${human(m.size)}.`],
  }[m.status];
  return h("div", { class: "next" }, starter(text, body, errors, m.status !== "verified"), h("p", {}, why));
}

let lastFolder = "";     // kept when the page redraws after a command

function restoreSection(m, errors) {
  const folder = h("input", { type: "text", id: "folder", autocomplete: "off", spellcheck: "false", placeholder: "E:\\restored",
    value: lastFolder, oninput: () => { lastFolder = folder.value; } });
  const replace = h("input", { type: "checkbox", id: "replace" });
  const body = (action) => () => ({ action, id: m.id, folder: folder.value, replace: replace.checked });
  return h("section", {}, h("h2", {}, "Restore"),
    h("p", {}, `Writes ${human(m.size)} to a folder and checks every file. If Telegram can't supply a part, another copy is used.`),
    h("div", { class: "row" }, h("div", { class: "field wide" }, h("label", { for: "folder" }, "Folder"), folder)),
    h("label", { class: "tick", for: "replace" }, replace, "Replace files there that differ from the archive"),
    h("div", { class: "actions" }, starter("Restore to this folder", body("restore"), errors, m.status === "verified"),
      starter("Make it a second copy", body("export"), errors)),
    h("p", { class: "muted" }, "A second copy, such as one on an external drive, is read back to check the drive and remembered for later restores and repairs."));
}

function downloadSection(m) {
  const problem = h("div", { role: "alert" });
  return h("section", {}, h("h2", {}, "Download"),
    features.includes("download")
      ? [h("p", {}, "Saves the model to the ModelVault folder in your Downloads and checks every file. ModelVault asks you on this PC first."),
        h("div", { class: "actions" }, downloader(m, problem, true)), busyNote(""), problem]
      : updateNote());
}

const canPublish = () => can("publish");

function publishSection(m) {
  const box = h("div", {}, h("p", { class: "muted", role: "status" }, "Checking what is public..."));
  const problem = h("div", { role: "alert" });
  const waiting = SITE ? "ModelVault is asking you on this PC. Choose Yes there to continue." : "";

  // The website's question appears on the PC. Here the page asks it.
  function act(text, action, question, main) {
    return h("button", { type: "button", class: main && "main", "data-starts": "1", disabled: mustWait(),
      onclick: () => (SITE || confirm(question)) && start({ action, id: m.id }, problem, waiting) }, text);
  }

  function setUp(text) {
    const status = h("p", { role: "status" });
    return h("div", { class: "next" }, h("button", { type: "button", onclick: async () => {
      try {
        await api("/api/github", {});
        status.textContent = "A page is opening in your browser. Come back here and reload when it says publishing is set up.";
      } catch (e) {
        status.textContent = e.message;
      }
    } }, text), status);
  }

  async function fill() {
    let now;
    try {
      now = await api("/api/publishing");
    } catch (e) {
      if (e instanceof NotConnected) return lost(e);
      box.replaceChildren(h("p", { class: "bad" }, e.message));
      return undefined;
    }
    const nodes = !now.ready ? [h("p", {}, "You can let anyone download this model from a public GitHub repo. That isn't set up on this PC yet."),
      setUp("Set up publishing")]
      : now.problem ? [h("p", { class: "bad" }, now.problem), !SITE && setUp("Change the repo or key")]
        : now.public.includes(m.id) ? [h("p", {}, word(["Public.", "good"]), ` Anyone can download it from ${now.repo} on GitHub.`),
          h("div", { class: "actions" }, act("Take it down", "unpublish",
            `Take down ${m.repo}?\n\nIt will be deleted from ${now.repo} on GitHub. Your private copy in Telegram stays.`))]
          : now.blocked[m.id] ? [h("p", {}, "This model can't be made public. ", now.blocked[m.id])]
            : [h("p", {}, `Uploads ${human(m.size)} to ${now.repo} on GitHub, where anyone can download it. It only becomes public once every file's checksum matches.`),
              h("div", { class: "actions" }, act("Make it public", "publish", `Make ${m.repo} public?\n\nAnyone will be able to download it.`))];
    box.replaceChildren(...nodes.filter(Boolean));
    return undefined;
  }
  fill();
  return h("section", {}, h("h2", {}, "Public download"), box, busyNote(`Making ${m.repo} public`), problem);
}

const TASKS = { "text-generation": "Text generation", "image-text-to-text": "Text from images and text" };
const whole = new Intl.NumberFormat("en");

function detailsSection(m) {
  const fact = (name, ...value) => h("div", {}, h("dt", {}, name), h("dd", {}, ...value));
  const list = h("dl", { class: "about" }, fact("Size", human(m.size)), fact("Licence", m.license || "Not stated"),
    fact("Added", when(m.created)), fact("Telegram parts", whole.format(m.parts.length)),
    fact("Repository", h("a", { href: `${HUB}/${m.repo}/tree/${m.commit}`, target: "_blank", rel: "noopener noreferrer" }, "View revision")));
  const version = h("div", { class: "wide" }, h("dt", {}, "Version"), h("dd", { class: "hash" }, m.commit));
  list.append(version);
  const source = h("p", { class: "muted", hidden: true });

  async function fill() {
    // ModelVault 1.3.0 and older don't keep these facts, so the website asks Hugging Face itself.
    const { facts: known, at, source: from, family, formats = [], quantizations = [] } = await (can("details")
      ? api(`/api/details?id=${m.id}`) : hubFacts(m.repo, m.commit)).catch(() => ({ facts: {} }));
    const task = known.task && (TASKS[known.task] || known.task.replaceAll("-", " ").replace(/^./, (c) => c.toUpperCase()));
    version.before(...[formats.length > 0 && fact("Format", formats.join(", ")),
      family && fact("Family", family),
      known.author && fact("Publisher", known.author),
      quantizations.length > 0 && fact("GGUF variants", quantizations.join(", ")),
      known.precision?.length && (formats.includes("Safetensors") || !formats.length) &&
        fact("Tensor types", known.precision.join(", ")),
      known.quantized_with && fact("Quantization method", known.quantized_with),
      known.parameters && fact("Parameters", brief.format(known.parameters)),
      known.context && fact("Context length", `${whole.format(known.context)} tokens`),
      known.architecture && fact("Architecture", known.architecture), task && fact("Made for", task),
      known.base && fact("Based on", h("a", { href: `${HUB}/${known.base}`, target: "_blank", rel: "noopener noreferrer" }, known.base))].filter(Boolean));
    if (!Object.keys(known).length) {
      source.textContent = "No additional model metadata is available for this revision.";
      source.hidden = false;
      return;
    }
    if (!at) return;
    source.textContent = from === "archive" ? "Parameters and similar facts were read from the stored files."
      : `Parameters and similar facts are what Hugging Face said on ${when(at)}.`;
    source.hidden = Object.keys(known).length === 0;
  }
  fill();
  return h("section", {}, h("h2", {}, "About this model"), list, source);
}

function filesSection(m) {
  const files = m.files.slice().sort((a, b) => b.size - a.size);
  const list = h("ul", { class: "files" });
  const summary = h("p", { class: "muted", role: "status" });
  const filter = h("input", { type: "search", placeholder: "Filter by file name or checksum", "aria-label": "Filter files",
    oninput: () => draw(20) });
  const more = h("button", { type: "button", onclick: () => draw(list.children.length + 20) }, "Show more files");
  function draw(limit) {
    const term = filter.value.toLowerCase().trim();
    const matches = files.filter(f => f.path.toLowerCase().includes(term) || f.hash?.toLowerCase().includes(term));
    list.replaceChildren(...matches.slice(0, limit).map(f => h("li", {}, h("strong", {}, f.path),
      h("span", {}, human(f.size)), h("span", { class: "muted" },
        f.parts === f.needed ? count(f.parts, "part", "parts") : `${f.parts} of ${f.needed} parts`),
      f.hash && h("details", { class: "checksum" }, h("summary", {}, f.hash.length === 64 ? "SHA-256" : "Git SHA-1"),
        h("code", { class: "hash" }, f.hash)))));
    summary.textContent = matches.length ? `Showing ${list.children.length} of ${matches.length} · ${human(matches.reduce((n, f) => n + f.size, 0))}` : "No matching files.";
    more.hidden = matches.length <= limit;
  }
  draw(20);
  return h("section", {}, h("h2", {}, count(files.length, "file", "files")), filter, summary, list, more);
}

function copiesSection(m, errors) {
  return h("section", {}, h("h2", {}, "Second copies"),
    m.copies.length === 0 ? h("p", {}, "None yet. To make one on a drive, use the restore box.")
      : h("ul", { class: "plain" }, m.copies.map((c) => h("li", {},
        h("span", { class: c.status === "damaged" ? "bad" : "" }, c.kind === "drive" ? `Drive, ${c.status}` : `Hugging Face, ${c.status}`),
        h("p", { class: "muted" }, c.location)))),
    m.copies.length > 0 && h("div", { class: "actions" }, starter("Check second copies", { action: "copies", id: m.id }, errors)),
    h("p", { class: "muted" }, "A private Hugging Face copy needs your login there, so it is made in the terminal: ",
      h("code", {}, `python modelvault.py mirror ${m.id}`)));
}

const modelTags = (m) => tags([nameOf(CATEGORIES, m.category), m.uncensored && "Uncensored", human(m.size),
  count(m.files.length, "file", "files"), m.license, m.commit.slice(0, 12)]);

async function modelPage(query) {
  const m = await api(`/api/model?id=${encodeURIComponent(query.get("id") || "")}`);
  const errors = h("div", { role: "alert" });
  const finished = m.status !== "incomplete";
  let labels = modelTags(m);
  const relabel = () => {
    const now = modelTags(m);
    labels.replaceWith(now);
    labels = now;
    countShelves();
  };
  const mark = h("button", { type: "button", onclick: async () => {
    try {
      await api("/api/mark", { repo: m.repo, important: !m.important });
      render(false);
    } catch (e) {
      errors.replaceChildren(h("p", { class: "bad" }, e.message));
    }
  } }, m.important ? "Remove the important mark" : "Mark as important");
  const side = [can("categories") && categorySection(m, relabel), finished && (SITE ? downloadSection(m) : restoreSection(m, errors)), finished && canPublish() && publishSection(m),
    !SITE && finished && copiesSection(m, errors)].filter(Boolean);
  for (const box of side) box.classList.add("panel");
  return [
    h("a", { class: "back", href: "#/" }, "← Your vault"), h("h1", {}, m.repo), facts(m),
    labels,
    h("div", { class: "split" },
      h("div", { class: "lead" }, strip(m, true), nextStep(m, errors), errors, detailsSection(m)),
      side.length > 0 && h("div", { class: "side" }, side),
      h("div", { class: "rest" }, filesSection(m),
        can("health") && healthSection(m), can("versions") && versionsSection(m),
        h("section", {}, h("h2", {}, "History"),
          h("ol", { class: "timeline" }, m.timeline.map((e) => h("li", {}, h("time", { datetime: e.at }, when(e.at)),
            h("span", {}, e.word, e.detail && `: ${e.detail}`, e.checks > 1 && ` (${e.checks} checks, last ${when(e.until)})`)))),
          !SITE && h("div", { class: "actions" }, mark)),
        can("saved-card") ? cardSection("Saved model card", `id=${m.id}`)
          : cardSection("Model card on Hugging Face", `repo=${encodeURIComponent(m.repo)}`))),
  ];
}

function select(id, label, options, value) {
  const box = h("select", { id, name: id }, options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
  return h("div", { class: "field" }, h("label", { for: id }, label), box);
}

const SHEETS = "M9 9h11v11H9z M5 15H4V4h11v1";
const TICK = "M5 13l5 5L20 7";

function drawing(path) {
  const make = (tag, props) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
    return node;
  };
  const svg = make("svg", { viewBox: "0 0 24 24", width: 22, height: 22, "aria-hidden": "true" });
  svg.append(make("path", { d: path, fill: "none", stroke: "currentColor", "stroke-width": 2 }));
  return svg;
}

function copyButton(repo) {
  const link = `${HUB}/${repo}`;
  const said = h("span", { class: "said", role: "status" });
  const refused = h("p", { class: "refused", role: "status" });
  let undo = 0;
  const button = h("button", { type: "button", class: "icon", title: "Copy link", "aria-label": `Copy the link to ${repo}`,
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(link);
      } catch {
        refused.textContent = `Your browser didn't allow copying. The link is ${link}`;
        return;
      }
      said.textContent = "Copied";
      button.replaceChildren(drawing(TICK));
      clearTimeout(undo);
      undo = setTimeout(() => {
        said.textContent = "";
        button.replaceChildren(drawing(SHEETS));
      }, 2000);
    } }, drawing(SHEETS));
  return [h("div", { class: "copy" }, said, button), refused];
}

const brief = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const EVIDENCE = { documented: "Documented", claimed: "Claimed", unclear: "Unclear" };

function markButton(repo, marks) {
  let important = repo in marks;
  const problem = h("span", { class: "bad", role: "alert" });
  const words = () => (important ? "Remove the important mark" : "Mark as important");
  const button = h("button", { type: "button", onclick: async () => {
    try {
      await api("/api/mark", { repo, important: !important });
      important = !important;
      button.textContent = words();
    } catch (e) {
      problem.textContent = e.message;
    }
  } }, words());
  return [button, problem];
}

function comparison() {
  const items = new Map();
  const box = h("div", { class: "comparison panel", hidden: true, tabindex: "-1" });
  const jump = h("button", { type: "button", class: "compare-jump", hidden: true, onclick: () => {
    box.focus({ preventScroll: true });
    box.scrollIntoView({ block: "start" });
  } });
  function draw() {
    box.hidden = jump.hidden = !items.size;
    jump.textContent = `View comparison (${items.size}/3) ↑`;
    const models = [...items.values()];
    const row = (label, get) => h("tr", {}, h("th", { scope: "row" }, label),
      models.map(m => h("td", {}, get(m) || "—")));
    const remove = (repo) => {
      items.delete(repo);
      draw();
    };
    box.replaceChildren(h("div", { class: "result-line" }, h("h2", {}, `Compare · ${items.size} of 3`),
      h("button", { type: "button", onclick: () => { items.clear(); draw(); } }, "Clear comparison")),
      h("div", { class: "table-wrap", tabindex: "0" }, h("table", { "aria-label": "Model comparison" },
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Model"),
          models.map(m => h("th", { scope: "col" }, h("a", { href: addLink(m.repo) }, m.repo))))),
        h("tbody", {}, row("Task", m => m.kind), row("Format", m => m.formats.join(", ")),
          row("Parameters", m => m.meta?.parameters && brief.format(m.meta.parameters)),
          row("Context", m => m.meta?.context && whole.format(m.meta.context)),
          row("Architecture", m => m.meta?.architecture), row("Licence", m => m.license),
          row("Access", m => m.gated ? "Gated" : "Open"), row("Downloads", m => whole.format(m.downloads)),
          row("Likes", m => whole.format(m.likes)), row("Updated", m => m.updated),
          row("Selection", m => h("button", { type: "button", "aria-label": `Remove ${m.repo}`, onclick: () => remove(m.repo) }, "Remove"))))),
      h("p", { class: "muted" }, "A dash means the Hub did not report this value. Choose a model name to see available files."));
    for (const button of view.querySelectorAll("[data-compare]")) update(button);
  }
  function update(button) {
    const selected = items.has(button.dataset.compare);
    button.setAttribute("aria-pressed", String(selected));
    button.disabled = !selected && items.size >= 3;
    button.textContent = selected ? "Selected" : "Compare";
  }
  function toggle(m) {
    const button = h("button", { type: "button", "data-compare": m.repo, "aria-label": `Compare ${m.repo}`, onclick: async () => {
      if (items.has(m.repo)) return removeFromList();
      if (items.size >= 3) return;
      items.set(m.repo, m);
      draw();
      if (!m.meta) m.meta = (await hubFacts(m.repo, "main").catch(() => ({ facts: {} }))).facts;
      if (items.get(m.repo) === m && box.isConnected) draw();
    } });
    function removeFromList() { items.delete(m.repo); draw(); }
    update(button);
    return button;
  }
  return { box, toggle, jump };
}

function found(r, vault, sort, compare) {
  const saved = vault && vault.models.find((m) => m.repo === r.repo && m.status !== "incomplete");
  return h("li", { class: "found" },
    h("h2", {}, h("a", { href: `${HUB}/${r.repo}`, target: "_blank", rel: "noopener noreferrer" }, r.repo)),
    copyButton(r.repo),
    h("a", { class: "button store", href: addLink(r.repo), "aria-label": `Store ${r.repo}` }, "Store"),
    tags([r.kind, ...r.formats, r.gated && "Gated"]),
    h("p", { class: "facts muted" },
      h("span", {}, `${brief.format(r.downloads)} downloads`), h("span", {}, `${brief.format(r.likes)} likes`),
      sort === "newest" ? r.created && h("span", {}, `Added ${r.created}`) : r.updated && h("span", {}, `Updated ${r.updated}`),
      h("span", {}, `Licence: ${r.license || "not stated"}`),
      r.gated && h("span", { class: "warn" }, "Accept its terms on Hugging Face first")),
    r.abliterated && h("p", { class: "evidence", hidden: true }),
    h("div", { class: "actions" }, compare.toggle(r),
      saved && h("a", { class: "button plain", href: modelLink(saved.id) }, "In your vault"),
      !SITE && vault && markButton(r.repo, vault.marks)));
}

// What each card says about abliteration, read by ModelVault on the PC. A few at a time, to go easy on Hugging Face.
async function addEvidence(items) {
  const waiting = items.filter(([r]) => r.abliterated);
  const worker = async () => {
    for (let next = waiting.shift(); next && next[1].isConnected; next = waiting.shift()) {
      const [r, node] = next;
      try {
        const { label, evidence } = await api(`/api/evidence?repo=${encodeURIComponent(r.repo)}`);
        const line = node.querySelector(".evidence");
        line.replaceChildren(h("strong", {}, `${EVIDENCE[label]}: `), evidence.join("; "));
        line.hidden = false;
      } catch (e) {
        if (e instanceof NotConnected) return;     // the label is extra, so the search carries on without it
      }
    }
  };
  await Promise.all([worker(), worker(), worker()]);
}

function findPage(query) {
  const words = h("input", { type: "search", id: "words", autocomplete: "off", spellcheck: "false", value: query.get("words") || "",
    placeholder: "qwen 8b, or a Hugging Face link" });
  const tick = (id, label) => {
    const box = h("input", { type: "checkbox", id, checked: query.get(id) === "1", onchange: () => run() });
    return [box, h("label", { class: "tick", for: id }, box, label)];
  };
  const order = select("sort", "Order", [["downloads", "Most downloaded"], ["likes", "Most liked"], ["newest", "Newest"],
    ["updated", "Recently updated"]], query.get("sort") || "downloads");
  const sort = order.querySelector("select");
  const compare = comparison();
  const format = select("format", "Format", [["", "All formats"], ["gguf", "GGUF"], ["safetensors", "Safetensors"],
    ["mlx", "MLX"], ["onnx", "ONNX"]], query.get("gguf") === "1" ? "gguf" : query.get("format"));
  const task = select("task", "Task", [["", "All tasks"], ["text-generation", "Text generation"],
    ["image-text-to-text", "Image + text"], ["text-to-image", "Text to image"], ["feature-extraction", "Embeddings"],
    ["automatic-speech-recognition", "Speech recognition"]], query.get("task"));
  const license = select("license", "Licence", [["", "All licences"], ["apache-2.0", "Apache 2.0"],
    ["mit", "MIT"], ["bsd-3-clause", "BSD 3-Clause"], ["openrail", "OpenRAIL"]], query.get("license"));
  const [openOnly, openLabel] = tick("open", "Hide gated models");
  const [unsaved, unsavedLabel] = tick("unsaved", "Hide saved models");
  const [abliterated, abliteratedLabel] = tick("abliterated", "Abliterated only");
  const status = h("p", { class: "muted", role: "status" });
  const list = h("ul", { class: "models" });
  const more = h("button", { type: "button", hidden: true, onclick: () => load() }, "Load more");
  const vaultProblem = h("p", { class: "bad", role: "alert", hidden: true });
  let search = null;
  let typing = 0;

  // The results come from Hugging Face, so they still show when the vault can't be read.
  function noVault(e) {
    vaultProblem.textContent = "Vault status is unavailable. Showing Hugging Face results without checking saved models.";
    vaultProblem.hidden = false;
    return null;
  }

  async function load() {
    const mine = search;
    more.disabled = true;
    if (list.children.length === 0) status.textContent = "Searching Hugging Face...";
    try {
      const [models, vault] = await Promise.all([mine.more(20), connected ? api("/api/vault").catch(noVault) : null]);
      if (mine !== search) return;
      if (vault) vaultProblem.hidden = true;
      const stored = new Set((vault?.models || []).filter(m => m.status !== "incomplete").map(m => m.repo));
      const items = models.filter(r => !(openOnly.checked && r.gated) && !(unsaved.checked && stored.has(r.repo)))
        .map((r) => [r, found(r, vault, sort.value, compare)]);
      list.append(...items.map(([, node]) => node));
      more.hidden = mine.finished;
      const shown = list.children.length;
      status.className = "muted";
      status.textContent = shown === 0 ? (mine.finished ? "No models matched. Try fewer words or clear filters." : "No matches on this page. Load more or change filters.")
        : `${count(shown, "model", "models")} shown${mine.finished ? ", and that's all of them" : ""}. ${
          abliterated.checked ? "Abliterated is what each repo says about itself. ModelVault hasn't tested them." : ""}`;
      if (vault) addEvidence(items);
    } catch (e) {
      if (mine !== search) return;
      status.className = "bad";
      status.textContent = e.message;
      more.hidden = false;
    }
    more.textContent = status.className === "bad" ? "Try again" : "Load more";
    more.disabled = false;
  }

  function run() {
    clearTimeout(typing);
    const options = { words: searchWords(words.value), sort: sort.value, abliterated: abliterated.checked };
    const wanted = new URLSearchParams({ words: words.value.trim(), sort: options.sort });
    for (const field of [format, task, license]) {
      const input = field.querySelector("select");
      options[input.id] = input.value;
      if (input.value) wanted.set(input.id, input.value);
    }
    for (const box of [openOnly, unsaved, abliterated]) if (box.checked) wanted.set(box.id, "1");
    history.replaceState(null, "", `#/find?${wanted}`);
    search = new HubSearch(options);
    list.replaceChildren();
    more.hidden = true;
    load();
  }

  words.addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(() => words.isConnected && run(), 500);
  });
  for (const field of [sort, format, task, license]) field.addEventListener("change", run);
  const reset = h("button", { type: "button", onclick: () => {
    for (const field of [format, task, license]) field.querySelector("select").value = "";
    for (const box of [openOnly, unsaved, abliterated]) box.checked = false;
    sort.value = "downloads";
    run();
  } }, "Clear filters");
  run();
  return [h("h1", {}, "Find models"),
    h("p", { class: "muted intro" }, "Search Hugging Face and compare up to three repositories before choosing files."),
    h("form", { class: "panel", onsubmit: (e) => { e.preventDefault(); run(); } },
      h("div", { class: "row" }, h("div", { class: "field wide" }, h("label", { for: "words" }, "Search every public model on Hugging Face"), words), order),
      h("div", { class: "row facets" }, format, task, license),
      h("div", { class: "ticks" }, openLabel, connected && unsavedLabel, abliteratedLabel, reset)),
    compare.box, vaultProblem, status, compare.jump, list, more];
}

// ---------------------------------------------------------------- moving between pages

const PAGES = { "/": ["vault", vaultPage, "Your vault"], "/find": ["find", findPage, "Find models"],
  "/add": ["vault", addPage, "Choose versions"], "/model": ["vault", modelPage, "Model"],
  "/transfers": ["transfers", transfersPage, "Transfers", "queue"], "/health": ["health", healthPage, "Health", "health"],
  "/pc": ["pc", pcPage, "This PC", "status"] };
let latest = 0;

async function render(moved) {
  setNavDrawer(false);
  const mine = ++latest;
  const [path, query] = location.hash.replace(/^#/, "").split("?");
  const known = PAGES[path] && (!PAGES[path][3] || can(PAGES[path][3])) ? PAGES[path] : PAGES["/"];
  const [tab, page, title] = connected || onFind() ? known : ["vault", connectPage, "Connect this PC"];
  onTick = null;
  showJob();
  const draw = (nodes) => {
    if (mine === latest) view.replaceChildren(...nodes.filter(Boolean));
  };
  document.title = `${title} - ModelVault`;
  showConnection();
  for (const a of document.querySelectorAll("nav a")) {
    if (a.dataset.page === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (moved) draw([h("p", { role: "status" }, path === "/add" ? "Asking Hugging Face for the file list..." : "Loading...")]);
  try {
    draw(await page(new URLSearchParams(query || ""), draw));
  } catch (e) {
    if (e instanceof NotConnected) return lost(e);
    if (!(e instanceof Problem)) throw e;
    draw([h("h1", {}, title), h("div", { class: "note problem", role: "alert" }, h("p", {}, e.message)),
      path === "/add" ? linkForm() : h("button", { type: "button", onclick: () => render(true) }, "Try again")]);
  }
  // The menu shows the shelves on every page, also when this one was opened directly.
  if (connected && page !== vaultPage) countShelves();
  if (moved && mine === latest) {
    window.scrollTo(0, 0);
    view.focus({ preventScroll: true });
  }
}

byId("skip").addEventListener("click", (e) => {
  e.preventDefault();
  view.focus();
});

const navDrawer = byId("app-nav");
const navBackdrop = byId("drawer-backdrop");
const navOpen = byId("nav-open");
const navClose = byId("nav-close");

function setNavDrawer(open) {
  if (!navDrawer || !navBackdrop || !navOpen) return;
  navDrawer.classList.toggle("open", open);
  navBackdrop.hidden = !open;
  navOpen.setAttribute("aria-expanded", String(open));
  if (open && navClose) navClose.focus();
}
if (navOpen) navOpen.addEventListener("click", () => setNavDrawer(true));
if (navClose) navClose.addEventListener("click", () => { setNavDrawer(false); navOpen.focus(); });
if (navBackdrop) navBackdrop.addEventListener("click", () => setNavDrawer(false));

const onVault = (address) => /^(#\/?(\?.*)?)?$/.test(address);

window.addEventListener("hashchange", (e) => {
  setNavDrawer(false);
  if (!connected) ++attempt;
  if (!SITE && location.hash.startsWith("#token=")) {
    token = takeToken();
    followJob();
  }
  render(!(connected && onVault(location.hash) && onVault(new URL(e.oldURL).hash)));
});

showConnection();
if (SITE) {
  // Only a browser that has connected before looks for the PC by itself, so a first visit asks nothing.
  if (onFind()) render(false);
  tryConnection().catch(() => false).then((yes) => (yes || !onFind()) && render(false));
  setInterval(() => connected && followJob(), 5 * 60_000);     // the program on the PC closes when nobody uses it
} else {
  followJob().then(() => render(false));
}

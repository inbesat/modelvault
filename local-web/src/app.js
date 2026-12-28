import { ApiProblem, fetchJob, startJob, stopJob, takeTokenFromHash } from "./api.js";
import { badge, formatProgressNumbers, h, humanBytes, ICONS, noticeBox, svgIcon } from "./components/ui.js";
import { renderAddView } from "./views/add.js";
import { renderFindView } from "./views/find.js";
import { renderLocalModelView } from "./views/localModel.js";
import { renderOnboardingView } from "./views/onboarding.js";
import { renderSharedCatalogueView } from "./views/sharedCatalogue.js";
import { renderSyncDashboardView } from "./views/syncDashboard.js";
import { renderVaultView } from "./views/vault.js";

const NAV_ICONS = {
  vault: ICONS.vault,
  find: ICONS.find,
  shared: ICONS.shared,
  sync: ICONS.sync,
  onboarding: ICONS.onboarding,
};

for (const link of document.querySelectorAll(".nav-link[data-route]")) {
  const slot = link.querySelector(".nav-icon");
  if (slot && NAV_ICONS[link.dataset.route]) slot.replaceChildren(svgIcon(NAV_ICONS[link.dataset.route], 16));
}

// Theme preference (non-sensitive local UI setting)
const themeSelect = document.getElementById("theme-select");
function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
  else root.removeAttribute("data-theme");
}
const savedTheme = (() => {
  try { return localStorage.getItem("mv.theme") || "system"; } catch { return "system"; }
})();
themeSelect.value = savedTheme;
applyTheme(savedTheme);
themeSelect.addEventListener("change", (e) => {
  const val = e.target.value;
  applyTheme(val);
  try { localStorage.setItem("mv.theme", val); } catch {}
});

// Mobile Navigation Drawer
const sidebar = document.getElementById("sidebar");
const backdrop = document.getElementById("drawer-backdrop");
const navOpenBtn = document.getElementById("nav-open");
const navCloseBtn = document.getElementById("nav-close");

function setDrawer(open) {
  sidebar.classList.toggle("open", open);
  backdrop.hidden = !open;
  navOpenBtn.setAttribute("aria-expanded", String(open));
  if (open) navCloseBtn.focus();
}
navOpenBtn.addEventListener("click", () => setDrawer(true));
navCloseBtn.addEventListener("click", () => { setDrawer(false); navOpenBtn.focus(); });
backdrop.addEventListener("click", () => setDrawer(false));

// Global Running Job Poller & Progress Banner
let currentJob = null;
let jobDismissed = false;
let jobPollTimer = 0;

function showJobBanner() {
  const box = document.getElementById("job-banner");
  box.hidden = !currentJob || jobDismissed;
  if (box.hidden) return;
  const running = currentJob.state === "running";
  const stopping = running && Boolean(currentJob.stopping);
  const canResume = !running && Boolean(currentJob.resumable)
    && ["archive", "continue"].includes(currentJob.action) && Number.isInteger(currentJob.model_id);
  const p = currentJob.progress;
  const pct = currentJob.state === "done" ? 100 : p && p.total ? Math.min(100, (100 * p.done) / p.total) : 0;

  document.getElementById("job-title").textContent = currentJob.title;
  const stopBtn = document.getElementById("job-stop");
  stopBtn.hidden = !running;
  stopBtn.disabled = stopping;
  document.getElementById("job-retry").hidden = !canResume;
  document.getElementById("job-close").hidden = running;
  const bar = document.getElementById("job-bar");
  bar.hidden = !p;
  bar.setAttribute("aria-valuenow", pct.toFixed(0));
  document.getElementById("job-fill").style.width = `${pct}%`;
  document.getElementById("job-numbers").textContent = !p
    ? ""
    : running
      ? formatProgressNumbers(p)
      : currentJob.state === "done"
        ? ""
        : `${pct.toFixed(1)}%, ${humanBytes(p.done)} of ${humanBytes(p.total)} uploaded`;

  const stateEl = document.getElementById("job-state");
  const text = stopping
    ? "Stopping..."
    : running
      ? (p ? "" : "Working...")
      : ({ done: currentJob.message || "Finished.", stopped: "Stopped. Finished parts are kept.", failed: currentJob.message || "Failed." }[currentJob.state] || "");
  if (stateEl.textContent !== text) stateEl.textContent = text;
  stateEl.className = `page-subtitle${currentJob.state === "failed" ? " text-bad" : ""}`;

  const log = currentJob.log || [];
  document.getElementById("job-details").hidden = log.length === 0;
  document.getElementById("job-log").textContent = log.join("\n");
}

function tellBusyNote(note) {
  note.hidden = !currentJob || currentJob.state !== "running";
  if (note.hidden) return;
  const p = currentJob.progress;
  const nums = formatProgressNumbers(p);
  note.textContent = currentJob.title === note.dataset.own
    ? (p ? `Running: ${nums}. Keep this PC on and awake.` : "Starting task...")
    : `Busy now: ${currentJob.title}${p ? `, ${nums}` : ""}. Wait for it to finish or stop it at the top of the page.`;
}

function syncJobButtons() {
  const running = Boolean(currentJob && currentJob.state === "running");
  for (const btn of document.querySelectorAll("[data-starts]")) {
    btn.disabled = btn.dataset.off === "1" || running;
  }
  for (const note of document.querySelectorAll(".busy")) tellBusyNote(note);
}

async function followJob() {
  clearTimeout(jobPollTimer);
  const beforeState = currentJob && currentJob.state;
  try {
    const reply = await fetchJob();
    currentJob = reply.job;
    showJobBanner();
  } catch (e) {
    if (beforeState === "running") {
      document.getElementById("job-state").textContent = e.message;
      document.getElementById("job-numbers").textContent = "";
    }
  }
  if (beforeState === "running" && (!currentJob || currentJob.state !== "running")) renderRoute(false);
  if (currentJob && currentJob.state === "running") jobPollTimer = setTimeout(followJob, 1000);
  syncJobButtons();
}

document.getElementById("job-stop").addEventListener("click", async (e) => {
  e.target.disabled = true;
  document.getElementById("job-state").textContent = "Stopping...";
  try {
    await stopJob();
  } catch (err) {
    document.getElementById("job-state").textContent = err.message;
    e.target.disabled = false;
  } finally {
    followJob();
  }
});

document.getElementById("job-retry").addEventListener("click", async (e) => {
  if (!currentJob || !Number.isInteger(currentJob.model_id)) return;
  const btn = e.target;
  btn.disabled = true;
  document.getElementById("job-state").textContent = "Starting...";
  try {
    await startJob({ action: "continue", id: currentJob.model_id });
    jobDismissed = false;
    await followJob();
  } catch (err) {
    document.getElementById("job-state").textContent = err.message;
    document.getElementById("job-state").className = "page-subtitle text-bad";
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("job-close").addEventListener("click", () => {
  jobDismissed = true;
  showJobBanner();
  document.getElementById("main-content").focus();
});

// Sidebar & Chrome Context
function updateChromeFromVault(vault) {
  document.getElementById("nav-count-vault").textContent = String((vault.models || []).length);
  document.getElementById("nav-count-shared").textContent = "E1–E6";

  const out = vault.outbox_summary || {};
  const badgeEl = document.getElementById("nav-badge-sync");
  if ((out.dead || 0) > 0) {
    badgeEl.textContent = String(out.dead);
    badgeEl.className = "nav-badge bad";
  } else if ((out.pending || 0) > 0) {
    badgeEl.textContent = String(out.pending);
    badgeEl.className = "nav-badge warn";
  } else {
    badgeEl.textContent = "Off";
    badgeEl.className = "nav-badge";
  }

  document.getElementById("sidebar-context").replaceChildren(
    h("div", { class: "context-row" },
      h("span", { class: "context-k" }, "Vault DB"),
      badge("Local SQLite", "ok")),
    h("div", { class: "context-row" },
      h("span", { class: "context-k" }, "Telegram"),
      badge(vault.connected ? "Connected" : "Not setup", vault.connected ? "ok" : "warn")),
    h("div", { class: "context-row" },
      h("span", { class: "context-k" }, "Cloud Sync"),
      badge("Pending E1–E6", "neutral"))
  );

  const pill = document.getElementById("header-sync-pill");
  pill.className = vault.connected ? "sync-pill ok" : "sync-pill warn";
  pill.replaceChildren(
    h("span", { class: "status-dot", "aria-hidden": "true" }),
    vault.connected ? "Local Vault Ready · Cloud sync pending" : "Telegram setup needed"
  );
  if (vault.tool_version) document.getElementById("sidebar-version").textContent = `${vault.tool_version} · localhost`;
}

// App Controller Context shared with views
let latestRender = 0;

const ctx = {
  isJobRunning: () => Boolean(currentJob && currentJob.state === "running"),
  setVaultSummary: updateChromeFromVault,
  refresh: () => renderRoute(false),
  async runJob(body, errorBox) {
    errorBox.replaceChildren();
    try {
      await startJob(body);
      jobDismissed = false;
      await followJob();
      document.getElementById("job-banner").scrollIntoView({ block: "start" });
    } catch (e) {
      errorBox.replaceChildren(noticeBox({ tone: "bad", title: "Could not start command", body: e.message, live: "alert" }));
    }
  },
  starterButton(label, bodyOrFn, errorBox, primary = false) {
    return h("button", {
      type: "button",
      class: primary ? "primary" : "",
      "data-starts": "1",
      disabled: ctx.isJobRunning(),
      onclick: () => ctx.runJob(typeof bodyOrFn === "function" ? bodyOrFn() : bodyOrFn, errorBox),
    }, label);
  },
  busyNote(ownTitle) {
    const note = h("p", { class: "busy", "data-own": ownTitle });
    tellBusyNote(note);
    return note;
  },
};

function parseRoute() {
  const raw = location.hash.replace(/^#/, "");
  const [path, qs] = raw.split("?");
  return { path: path || "/vault", query: new URLSearchParams(qs || "") };
}

const ROUTES = {
  "/": ["vault", ["This Computer", "Local Vault"], "Local Vault", (q) => renderVaultView(ctx, q)],
  "/vault": ["vault", ["This Computer", "Local Vault"], "Local Vault", (q) => renderVaultView(ctx, q)],
  "/find": ["find", ["This Computer", "Find Models"], "Find Models", (q) => renderFindView(ctx, q)],
  "/add": ["vault", ["Local Vault", "Inspect & Store"], "Inspect Versions", (q) => renderAddView(ctx, q)],
  "/model": ["vault", ["Local Vault", "Archive Detail"], "Model Detail", (q) => renderLocalModelView(ctx, q)],
  "/shared": ["shared", ["Workspace Catalogue", "Shared Catalogue"], "Shared Catalogue", () => renderSharedCatalogueView(false)],
  "/shared/model": ["shared", ["Shared Catalogue", "Model Detail"], "Shared Model", () => renderSharedCatalogueView(true)],
  "/sync": ["sync", ["Synchronization", "Sync & Outbox"], "Sync & Outbox", () => renderSyncDashboardView(ctx)],
  "/onboarding": ["onboarding", ["Synchronization", "Setup & Connections"], "Setup & Connections", () => renderOnboardingView(ctx)],
};

async function renderRoute(moved = true) {
  const mine = ++latestRender;
  const { path, query } = parseRoute();
  const [tab, crumbs, title, loader] = ROUTES[path] || ROUTES["/vault"];

  document.title = `${title} - ModelVault`;
  for (const link of document.querySelectorAll(".nav-link[data-route]")) {
    if (link.dataset.route === tab) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.getElementById("topbar-title").replaceChildren(
    h("span", {}, crumbs[0]),
    h("span", { class: "crumb-sep", "aria-hidden": "true" }, "/"),
    h("strong", {}, path === "/model" ? `Archive #${query.get("id") || "1"}` : crumbs[1])
  );

  const main = document.getElementById("main-content");
  if (moved) main.replaceChildren(h("p", { class: "page-subtitle", role: "status" }, path === "/add" ? "Inspecting Hugging Face repository..." : "Loading..."));

  try {
    const nodes = await loader(query);
    if (mine !== latestRender) return;
    main.replaceChildren(...nodes.filter(Boolean));
    syncJobButtons();
  } catch (e) {
    if (mine !== latestRender) return;
    if (!(e instanceof ApiProblem)) throw e;
    main.replaceChildren(
      h("h1", {}, title),
      noticeBox({ tone: "bad", title: "Could not load view", body: e.message, live: "alert" }),
      h("div", { class: "page-actions" },
        h("button", { type: "button", class: "primary", onclick: () => renderRoute(true) }, "Try again"),
        h("a", { class: "btn", href: "#/vault" }, "Return to Local Vault"))
    );
  }

  if (moved && mine === latestRender) {
    setDrawer(false);
    window.scrollTo(0, 0);
    main.focus({ preventScroll: true });
  }
}

document.getElementById("skip-link").addEventListener("click", (e) => {
  e.preventDefault();
  document.getElementById("main-content").focus();
});

window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#token=")) {
    takeTokenFromHash();
    followJob();
  }
  renderRoute(true);
});

takeTokenFromHash();
followJob().then(() => renderRoute(false));

import { ApiProblem, fetchHealth, fetchJob, fetchLocalVault, fetchQueue, fetchQueueJob, queueAction, startJob, takeTokenFromHash } from "./api.js";
import { badge, CATEGORY_KINDS, formatProgressNumbers, h, ICONS, noticeBox, retryButtonLabel, svgIcon, withInviteLinks } from "./components/ui.js";
import { renderAddView } from "./views/add.js";
import { renderFindView } from "./views/find.js";
import { renderHealthView } from "./views/health.js";
import { renderLocalModelView } from "./views/localModel.js";
import { renderOnboardingView } from "./views/onboarding.js";
import { renderPcView } from "./views/pc.js";
import { renderSharedCatalogueView } from "./views/sharedCatalogue.js";
import { renderSyncDashboardView } from "./views/syncDashboard.js";
import { renderTransfersView } from "./views/transfers.js";
import { renderVaultView } from "./views/vault.js";

const NAV_ICONS = {
  vault: ICONS.vault,
  find: ICONS.find,
  transfers: ICONS.transfers,
  health: ICONS.health,
  pc: ICONS.pc,
  shared: ICONS.shared,
  sync: ICONS.sync,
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

// Global Running Job Poller & Progress Dock
let currentJob = null;
let jobDismissed = false;
let jobPollTimer = 0;
let jobTickHandler = null;
let jobRetryMeta = null;

function showJobBanner() {
  const box = document.getElementById("job-banner");
  const onTransfers = location.hash.startsWith("#/transfers");
  if (onTransfers && currentJob && currentJob.state !== "running") jobDismissed = true;
  box.hidden = !currentJob || jobDismissed || onTransfers;
  if (box.hidden) return;

  const running = currentJob.state === "running";
  const stopping = running && Boolean(currentJob.stopping);
  const canPause = running && !stopping && ["archive", "continue"].includes(currentJob.action) && Number.isInteger(currentJob.model_id);
  const key = `${currentJob.id}:${currentJob.state}`;
  let retryLabel = null;
  if (!running && currentJob.resumable !== undefined) {
    if (currentJob.resumable) retryLabel = retryButtonLabel(currentJob.action, currentJob.state === "stopped" ? "cancelled" : currentJob.state);
  } else if (!running && jobRetryMeta && jobRetryMeta.key === key) {
    retryLabel = jobRetryMeta.label;
  }

  const p = currentJob.progress;
  const pct = currentJob.state === "done" ? 100 : p && p.total ? Math.min(100, (100 * p.done) / p.total) : 0;
  document.getElementById("job-title").textContent = currentJob.title;
  document.getElementById("job-queue").hidden = false;
  document.getElementById("job-pause").hidden = !canPause;

  const stopBtn = document.getElementById("job-stop");
  stopBtn.hidden = !running;
  stopBtn.disabled = stopping;
  const retryBtn = document.getElementById("job-retry");
  retryBtn.hidden = !retryLabel;
  if (retryLabel) retryBtn.textContent = retryLabel;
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
        : `Last reported · ${formatProgressNumbers(p)}`;

  const stateEl = document.getElementById("job-state");
  const text = stopping
    ? "Stopping..."
    : running
      ? (p ? "" : "Working...")
      : ({ done: currentJob.message || "Finished.", stopped: currentJob.message || "Stopped. Finished parts are kept.", failed: currentJob.message || "Failed." }[currentJob.state] || "");
  if (stateEl.textContent !== text) stateEl.replaceChildren(...withInviteLinks(text));
  stateEl.className = `page-subtitle${currentJob.state === "failed" ? " text-bad" : stopping ? " text-warn" : ""}`;

  const log = currentJob.log || [];
  document.getElementById("job-details").hidden = log.length === 0;
  document.getElementById("job-log").textContent = log.join("\n");
}

async function checkJobRetryMeta() {
  if (!currentJob || !["stopped", "failed"].includes(currentJob.state) || currentJob.resumable !== undefined) {
    jobRetryMeta = null;
    return;
  }
  const key = `${currentJob.id}:${currentJob.state}`;
  if (jobRetryMeta && jobRetryMeta.key === key) return;
  jobRetryMeta = { key, label: null };
  try {
    const row = await fetchQueueJob(currentJob.id);
    if (!currentJob || `${currentJob.id}:${currentJob.state}` !== key) return;
    const mayRetry = ["failed", "cancelled", "interrupted"].includes(row.state) && !(row.after_job && !row.started_at);
    jobRetryMeta = { key, label: mayRetry ? retryButtonLabel(row.action, row.state) : null };
  } catch {
    if (currentJob && `${currentJob.id}:${currentJob.state}` === key) jobRetryMeta = { key, label: null };
  }
  showJobBanner();
}

function tellBusyNote(note) {
  note.hidden = !currentJob || currentJob.state !== "running";
  if (note.hidden) return;
  const p = currentJob.progress;
  const nums = formatProgressNumbers(p);
  note.textContent = currentJob.title === note.dataset.own
    ? (p ? `Running: ${nums}. Keep this PC on and awake.` : "Starting task...")
    : `Busy now: ${currentJob.title}${p ? `, ${nums}` : ""}. Additional requests wait cleanly in Transfers.`;
}

function syncJobButtons() {
  const running = Boolean(currentJob && currentJob.state === "running");
  for (const btn of document.querySelectorAll("[data-starts]")) {
    btn.disabled = btn.dataset.pending === "1" || btn.dataset.off === "1";
  }
  for (const note of document.querySelectorAll(".busy")) tellBusyNote(note);
  const trBadge = document.getElementById("nav-badge-transfers");
  if (trBadge) {
    if (running) {
      trBadge.hidden = false;
      trBadge.textContent = "Live";
      trBadge.className = "nav-badge ok";
    }
  }
}

const formBusyInView = () => {
  const main = document.getElementById("main-content");
  return /^#\/(add|pc|onboarding)/.test(location.hash) || main.querySelector("[data-unsaved]")
    || (main.contains(document.activeElement) && document.activeElement.matches("input, select"));
};

async function followJob() {
  clearTimeout(jobPollTimer);
  const beforeState = currentJob && currentJob.state;
  const beforeId = currentJob && currentJob.id;
  try {
    const reply = await fetchJob();
    currentJob = reply.job;
    if (currentJob && currentJob.id !== beforeId) jobDismissed = false;
    showJobBanner();
    checkJobRetryMeta();
  } catch (e) {
    if (beforeState === "running") {
      document.getElementById("job-state").textContent = e.message;
      document.getElementById("job-numbers").textContent = "";
    }
  }
  if (jobTickHandler) await jobTickHandler();
  else if (beforeState === "running" && (currentJob?.state !== "running" || currentJob?.id !== beforeId) && !formBusyInView()) renderRoute(false);
  if (currentJob?.state === "running" || jobTickHandler) {
    jobPollTimer = setTimeout(followJob, currentJob?.state === "running" ? 1000 : 3500);
  }
  syncJobButtons();
}

document.getElementById("job-pause").addEventListener("click", async () => {
  if (!currentJob) return;
  try {
    await queueAction("pause-upload", { id: currentJob.id });
  } catch (err) {
    document.getElementById("job-state").textContent = err.message;
  }
  followJob();
});

document.getElementById("job-stop").addEventListener("click", async (e) => {
  if (!currentJob) return;
  e.target.disabled = true;
  document.getElementById("job-state").textContent = "Stopping...";
  try {
    await queueAction("cancel", { id: currentJob.id });
  } catch (err) {
    document.getElementById("job-state").textContent = err.message;
    e.target.disabled = false;
  } finally {
    followJob();
  }
});

document.getElementById("job-retry").addEventListener("click", async (e) => {
  if (!currentJob) return;
  const btn = e.target;
  btn.disabled = true;
  document.getElementById("job-state").textContent = "Starting...";
  try {
    if (["archive", "continue"].includes(currentJob.action) && Number.isInteger(currentJob.model_id)) {
      await startJob({ action: "continue", id: currentJob.model_id });
    } else {
      await queueAction("retry", { id: currentJob.id });
    }
    jobDismissed = false;
    jobRetryMeta = null;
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
function updateSidebarCategories(models, activeCategory = "") {
  const heading = document.getElementById("nav-cat-heading");
  const container = document.getElementById("sidebar-categories");
  if (!heading || !container) return;
  const counts = CATEGORY_KINDS.map(([key, name]) => {
    const n = models.filter((m) => (key === "uncensored" ? m.uncensored : (m.category || "none") === key)).length;
    return [key, name, n];
  }).filter(([key, , n]) => n > 0 || key === activeCategory);
  heading.hidden = container.hidden = counts.length === 0;
  if (counts.length === 0) {
    container.replaceChildren();
    return;
  }
  container.replaceChildren(
    ...counts.map(([key, name, n]) =>
      h("a", {
        class: "nav-link sidebar-cat-link",
        href: `#/vault?category=${encodeURIComponent(key)}`,
        ...(activeCategory === key ? { "aria-current": "page" } : {}),
      }, h("span", {}, name), h("span", { class: "nav-count" }, String(n)))
    )
  );
}

let chromeHydrated = false;

function updateChromeFromVault(vault, activeCategory = "") {
  chromeHydrated = true;
  document.getElementById("nav-count-vault").textContent = String((vault.models || []).length);
  document.getElementById("nav-count-shared").textContent = "E1–E6";

  const badCount = (vault.models || []).filter((m) => m.status === "damaged").length;
  const healthBadge = document.getElementById("nav-badge-health");
  if (healthBadge) {
    if (badCount > 0) {
      healthBadge.hidden = false;
      healthBadge.textContent = String(badCount);
      healthBadge.className = "nav-badge bad";
    } else {
      healthBadge.hidden = true;
    }
  }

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
    h("div", { class: "context-row" }, h("span", { class: "context-k" }, "Vault DB"), badge("Local SQLite", "ok")),
    h("div", { class: "context-row" }, h("span", { class: "context-k" }, "Telegram"), badge(vault.connected ? "Connected" : "Not setup", vault.connected ? "ok" : "warn")),
    h("div", { class: "context-row" }, h("span", { class: "context-k" }, "Cloud Sync"), badge("Pending E1–E6", "neutral"))
  );

  const pill = document.getElementById("header-sync-pill");
  pill.className = vault.connected ? "sync-pill ok" : "sync-pill warn";
  pill.replaceChildren(
    h("span", { class: "status-dot", "aria-hidden": "true" }),
    vault.connected ? "Local Vault Ready · Cloud sync pending" : "Telegram setup needed"
  );
  if (vault.tool_version) document.getElementById("sidebar-version").textContent = `${vault.tool_version} · 127.0.0.1`;

  updateSidebarCategories(vault.models || [], activeCategory);
}

// App Controller Context shared with views
let latestRender = 0;

const ctx = {
  isJobRunning: () => Boolean(currentJob && currentJob.state === "running"),
  getCurrentJob: () => currentJob,
  setTickHandler: (fn) => { jobTickHandler = fn; },
  refreshQueueNow: () => followJob(),
  setVaultSummary: updateChromeFromVault,
  refresh: () => renderRoute(false),
  async runJob(body, errorBox) {
    errorBox.replaceChildren();
    try {
      const { id } = await startJob(body);
      jobDismissed = false;
      await followJob();
      const waits = currentJob && (currentJob.id !== id || currentJob.state === "stopped");
      if (waits) {
        errorBox.replaceChildren(noticeBox({
          tone: "info",
          title: currentJob.state === "stopped" ? "Added to paused queue" : "Queued in Transfers",
          body: "Another operation is running ahead of it.",
          actions: [h("a", { class: "btn sm", href: "#/transfers" }, "Open Transfers")],
        }));
      } else {
        document.getElementById("job-banner").scrollIntoView({ block: "nearest" });
      }
    } catch (e) {
      errorBox.replaceChildren(noticeBox({ tone: "bad", title: "Could not start command", body: e.message, live: "alert" }));
    }
  },
  starterButton(label, bodyOrFn, errorBox, primary = false) {
    const btn = h("button", {
      type: "button",
      class: primary ? "primary" : "",
      "data-starts": "1",
      onclick: async () => {
        btn.dataset.pending = "1";
        btn.disabled = true;
        try {
          await ctx.runJob(typeof bodyOrFn === "function" ? bodyOrFn() : bodyOrFn, errorBox);
        } finally {
          delete btn.dataset.pending;
          btn.disabled = btn.dataset.off === "1";
        }
      },
    }, label);
    return btn;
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
  "/": ["vault", ["Archive", "Local Vault"], "Local Vault", (q) => renderVaultView(ctx, q)],
  "/vault": ["vault", ["Archive", "Local Vault"], "Local Vault", (q) => renderVaultView(ctx, q)],
  "/find": ["find", ["Discover", "Find Models"], "Find Models", (q) => renderFindView(ctx, q)],
  "/add": ["vault", ["Local Vault", "Inspect & Store"], "Inspect Versions", (q) => renderAddView(ctx, q)],
  "/model": ["vault", ["Local Vault", "Archive Detail"], "Model Detail", (q) => renderLocalModelView(ctx, q)],
  "/transfers": ["transfers", ["Operations", "Transfers"], "Transfers", () => renderTransfersView(ctx)],
  "/health": ["health", ["Operations", "Archive Health"], "Archive Health", () => renderHealthView(ctx)],
  "/pc": ["pc", ["System", "This PC & Setup"], "This PC & Setup", () => renderPcView(ctx)],
  "/onboarding": ["pc", ["System", "Setup & Connections"], "Setup & Connections", () => renderOnboardingView(ctx)],
  "/shared": ["shared", ["Cloud Preview", "Shared Catalogue"], "Shared Catalogue", () => renderSharedCatalogueView(false)],
  "/shared/model": ["shared", ["Cloud Preview", "Shared Model"], "Shared Model", () => renderSharedCatalogueView(true)],
  "/sync": ["sync", ["System", "Sync & Outbox"], "Sync & Outbox", () => renderSyncDashboardView(ctx)],
};

async function refreshGlobalBadges() {
  try {
    const [q, hData] = await Promise.all([fetchQueue(5000).catch(() => null), fetchHealth().catch(() => null)]);
    const trBadge = document.getElementById("nav-badge-transfers");
    if (trBadge && q) {
      const open = q.jobs.filter((j) => j.state === "running" || j.state === "queued").length;
      if (open > 0) {
        trBadge.hidden = false;
        trBadge.textContent = q.hold ? "Hold" : String(open);
        trBadge.className = q.hold ? "nav-badge warn" : "nav-badge ok";
      } else {
        trBadge.hidden = true;
      }
    }
    const hlBadge = document.getElementById("nav-badge-health");
    if (hlBadge && hData) {
      const needs = hData.models.filter((r) => r.level === "bad" || r.level === "warn").length;
      hlBadge.hidden = needs === 0;
      if (needs > 0) {
        hlBadge.textContent = String(needs);
        hlBadge.className = hData.counts.damaged > 0 ? "nav-badge bad" : "nav-badge warn";
      }
    }
  } catch {}
}

async function renderRoute(moved = true) {
  const mine = ++latestRender;
  jobTickHandler = null;
  showJobBanner();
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
    const nodes = await loader(query, () => mine === latestRender);
    if (mine !== latestRender) return;
    main.replaceChildren(...nodes.filter(Boolean));
    syncJobButtons();
    refreshGlobalBadges();
    if (!chromeHydrated) {
      // Views other than Vault/Find don't fetch the vault summary; a reload straight onto
      // them still needs the sidebar context, header pill and category counts.
      fetchLocalVault()
        .then((vault) => { if (!chromeHydrated) updateChromeFromVault(vault); })
        .catch(() => {});
    }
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

import { fetchQueue, fetchQueueJob, queueAction } from "../api.js";
import {
  badge,
  formatProgressNumbers,
  h,
  noticeBox,
  retryButtonLabel,
  shortDate,
  withInviteLinks,
} from "../components/ui.js";

const TRANSFER_BADGE = {
  queued: ["Queued", "neutral"],
  running: ["Running", "ok"],
  done: ["Finished", "ok"],
  failed: ["Failed", "bad"],
  cancelled: ["Stopped", "neutral"],
  interrupted: ["Interrupted", "warn"],
  skipped: ["Skipped", "warn"],
};

function mayRetry(j) {
  if (!["failed", "cancelled", "interrupted"].includes(j.state)) return false;
  if (j.after_job && !j.started_at) return false;
  return true;
}

function transferTimestamp(j) {
  if (j.state === "queued") return `Added ${shortDate(j.created_at)}`;
  if (j.state === "running") return `Started ${shortDate(j.started_at)}`;
  return j.finished_at ? shortDate(j.finished_at) : "";
}

function createTransferRow(j, act, position) {
  const barFill = h("div", { class: "progress-fill" });
  const track = h("div", { class: "progress-track", role: "progressbar", "aria-label": j.title, "aria-valuemin": "0", "aria-valuemax": "100" }, barFill);
  const numbersLine = h("p", { class: "page-subtitle num" });
  const printedPre = h("pre", { class: "log-box mono", tabindex: "0" });
  const details = h("details", {
    class: "mt-2",
    ontoggle: async () => {
      if (!details.open) return;
      try {
        const res = await fetchQueueJob(j.id);
        printedPre.textContent = (res.log || []).join("\n") || "Nothing logged yet.";
      } catch (e) {
        printedPre.textContent = e.message;
      }
    },
  }, h("summary", { class: "text-sm text-strong" }, "Terminal output"), printedPre);

  function updateProgress(now) {
    const p = now.progress;
    const shown = now.state !== "done" && p && p.total > 0;
    track.hidden = numbersLine.hidden = !shown;
    if (!shown) return;
    const pct = Math.max(0, Math.min(100, (100 * p.done) / p.total));
    barFill.style.width = `${pct}%`;
    track.setAttribute("aria-valuenow", pct.toFixed(0));
    numbersLine.textContent = now.state === "running" ? formatProgressNumbers(p) : `Last reported · ${formatProgressNumbers(p)}`;
  }
  updateProgress(j);

  const label = (text) => ({ "aria-label": `${text}: ${j.title}` });
  const isUpload = ["archive", "continue"].includes(j.action);
  const retryText = retryButtonLabel(j.action, j.state);
  const statusTuple = j.stopping ? ["Stopping...", "warn"] : (TRANSFER_BADGE[j.state] || ["Unknown", "neutral"]);
  const canMove = position > 1 && !j.after_job;

  const node = h("li", { class: "model-row" },
    h("div", { class: "model-row-top" },
      h("div", {},
        h("div", { class: "badges mb-1" },
          badge(statusTuple[0], statusTuple[1]),
          position && badge(j.after_job ? "Waiting for previous job" : `Queue #${position}`, "neutral"),
          j.origin && badge(`Origin: ${j.origin}`, "neutral")),
        j.model_id
          ? h("a", { class: "model-title", href: `#/model?id=${j.model_id}` }, j.title)
          : h("span", { class: "model-title" }, j.title)),
      h("span", { class: "muted-meta num" }, transferTimestamp(j))),
    numbersLine,
    track,
    j.message && h("p", { class: `page-subtitle ${j.state === "failed" ? "text-bad" : ""}` }, ...withInviteLinks(j.message)),
    h("div", { class: "page-actions mt-1" },
      canMove && h("button", { type: "button", class: "sm", ...label("Run next"), onclick: () => act("next", j.id) }, "Run next"),
      j.state === "running" && !j.stopping && isUpload && j.model_id &&
        h("button", { type: "button", class: "sm", ...label("Pause upload"), onclick: () => act("pause-upload", j.id) }, "Pause upload"),
      j.state === "queued" && h("button", { type: "button", class: "sm danger", ...label("Cancel"), onclick: () => act("cancel", j.id) }, "Cancel"),
      j.state === "running" && !j.stopping && h("button", { type: "button", class: "sm danger", ...label("Stop"), onclick: () => act("cancel", j.id) }, "Stop"),
      mayRetry(j) && h("button", { type: "button", class: "sm primary", ...label(retryText), onclick: () => act("retry", j.id) }, retryText)),
    j.state !== "queued" && details);

  return { node, updateProgress };
}

export async function renderTransfersView(ctx) {
  const errors = h("div", { role: "alert" });
  const stale = h("div", { role: "status", hidden: true });
  const holdSlot = h("div");
  const summaryLine = h("p", { class: "page-subtitle", role: "status" });
  const activeList = h("ul", { class: "model-list" });
  const historyList = h("ul", { class: "model-list" });
  const emptyCard = h("div", { class: "panel" },
    h("h2", {}, "No active or queued transfers"),
    h("p", { class: "page-subtitle" }, "All commands share one Telegram queue so checkpoints stay intact across uploads, verifies, and restores."),
    h("div", { class: "page-actions mt-2" },
      h("a", { class: "btn primary sm", href: "#/find" }, "Find Models"),
      h("a", { class: "btn sm", href: "#/vault" }, "Open Local Vault")));
  const historySection = h("section", { class: "section", hidden: true },
    h("div", { class: "section-head" }, h("h2", {}, "Earlier Transfers")),
    historyList);

  const pauseQueueBtn = h("button", {
    type: "button",
    hidden: true,
    onclick: () => act("pause"),
  }, "Pause after this one");

  const rowCache = new Map();
  let busyAction = false;
  let pollCounter = 0;

  async function act(what, id) {
    if (busyAction) return;
    busyAction = true;
    errors.replaceChildren();
    try {
      await queueAction(what, id === undefined ? {} : { id });
    } catch (e) {
      errors.replaceChildren(noticeBox({ tone: "bad", title: "Queue action failed", body: e.message, live: "alert" }));
    } finally {
      busyAction = false;
    }
    ctx.refreshQueueNow();
  }

  function renderSlice(listEl, jobs) {
    let waitIndex = 0;
    const nodes = jobs.map((j) => {
      const pos = j.state === "queued" ? ++waitIndex : null;
      const sig = JSON.stringify([j.state, j.message, j.stopping, j.model_id, pos]);
      let entry = rowCache.get(j.id);
      if (!entry || entry.sig !== sig) {
        entry = { ...createTransferRow(j, act, pos), sig };
        rowCache.set(j.id, entry);
      }
      entry.updateProgress(j);
      return entry.node;
    });
    if (nodes.length !== listEl.children.length || nodes.some((n, idx) => n !== listEl.children[idx])) {
      listEl.replaceChildren(...nodes);
    }
    listEl.hidden = nodes.length === 0;
  }

  async function applyQueueData(q) {
    stale.hidden = true;

    const validIds = new Set(q.jobs.map((j) => j.id));
    for (const id of rowCache.keys()) if (!validIds.has(id)) rowCache.delete(id);

    const open = q.jobs.filter((j) => j.state === "queued" || j.state === "running");
    const past = q.jobs.filter((j) => j.state !== "queued" && j.state !== "running");
    const running = open.find((j) => j.state === "running");
    const waiting = open.filter((j) => j.state === "queued").length;
    const failedCount = past.filter((j) => j.state === "failed" || j.state === "interrupted").length;

    summaryLine.textContent = [
      running ? "1 running" : "None running",
      `${waiting} queued`,
      q.hold ? "Queue held" : "Queue active",
      failedCount ? `${failedCount} need attention in history` : null,
    ].filter(Boolean).join(" · ");

    pauseQueueBtn.hidden = Boolean(q.hold) || waiting === 0;

    renderSlice(activeList, open);
    renderSlice(historyList, past);
    emptyCard.hidden = open.length > 0;
    historySection.hidden = past.length === 0;

    const holdKey = q.hold || "";
    if (holdSlot.dataset.holdKey !== holdKey) {
      holdSlot.dataset.holdKey = holdKey;
      holdSlot.replaceChildren(
        ...(q.hold
          ? [noticeBox({
            tone: "warn",
            title: "Transfers are on hold",
            body: q.hold,
            actions: [h("button", { type: "button", class: "primary sm", onclick: () => act("resume") }, "Carry on")],
          })]
          : [])
      );
    }
  }

  async function refresh() {
    const seq = ++pollCounter;
    const q = await fetchQueue(10000);
    if (seq !== pollCounter || !summaryLine.isConnected) return;
    await applyQueueData(q);
  }

  const initialQueue = await fetchQueue(10000);
  await applyQueueData(initialQueue);

  ctx.setTickHandler(() =>
    refresh().catch((e) => {
      stale.hidden = false;
      stale.replaceChildren(noticeBox({ tone: "warn", title: "Live queue update delayed", body: `${e.message} Retrying...` }));
    })
  );
  ctx.refreshQueueNow();

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Transfers"),
        summaryLine,
        h("p", { class: "page-subtitle" }, "One Telegram job executes at a time; paused uploads preserve completed parts on diskless checkpoints.")),
      h("div", { class: "page-actions" }, pauseQueueBtn)),
    errors,
    stale,
    holdSlot,
    emptyCard,
    activeList,
    historySection,
  ];
}

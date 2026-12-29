import { fetchHealth, fetchQueue } from "../api.js";
import { badge, countLabel, h, noticeBox, openConfirmDialog } from "../components/ui.js";

function renderRemedyButton(ctx, r, errors) {
  const codes = (r.reasons || []).map((x) => x.code);
  const has = (...wanted) => wanted.some((c) => codes.includes(c));
  if (has("damaged", "unfinished_repair")) {
    return h("button", {
      type: "button",
      class: "primary sm",
      "data-starts": "1",
      onclick: () => openConfirmDialog({
        title: `Repair ${r.repo}?`,
        description: "Re-uploads only damaged or missing Telegram parts from intact second copies or original repository files.",
        confirmLabel: "Start repair",
        onConfirm: () => ctx.runJob({ action: "repair", id: r.id }, errors),
      }),
    }, "Repair");
  }
  if (has("unfinished")) return ctx.starterButton("Continue storing", { action: "continue", id: r.id }, errors, true);
  if (has("never_verified", "old_check")) return ctx.starterButton("Verify", { action: "verify", id: r.id }, errors, false);
  if (has("never_looked_up")) return ctx.starterButton("Look up original", { action: "check", id: r.id }, errors, false);
  return null;
}

export async function renderHealthView(ctx) {
  const [{ models: rawModels, counts }, queue] = await Promise.all([
    fetchHealth(),
    fetchQueue(10000).catch(() => ({ jobs: [] })),
  ]);

  const moving = new Set(
    (queue.jobs || [])
      .filter((j) => (j.state === "queued" || j.state === "running") && (j.action === "archive" || j.action === "continue"))
      .map((j) => j.repo)
  );
  const models = (rawModels || []).filter((r) => !(r.status === "incomplete" && moving.has(r.repo)));
  const errors = h("div", { role: "alert" });

  if (models.length === 0) {
    return [
      h("div", { class: "page-head" },
        h("div", {}, h("h1", {}, "Archive Health"), h("p", { class: "page-subtitle" }, "Integrity checks, part scans, and upstream availability tracking.")),
        h("a", { class: "btn primary", href: "#/vault" }, "Open Local Vault")),
      noticeBox({
        tone: "info",
        title: "Nothing to check yet",
        body: "Store a model in Local Vault or sync your Telegram channel to populate archive health diagnostics.",
      }),
    ];
  }

  const bad = models.filter((r) => r.level === "bad");
  const risky = models.filter((r) => r.level === "warn");
  const fine = models.filter((r) => r.level === "note" || r.level === "good");
  const totalIssues = bad.length + risky.length;

  function renderBucket(title, rows, tone) {
    if (rows.length === 0) return null;
    return h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, title),
        badge(`${rows.length}`, tone)),
      h("ul", { class: "model-list" },
        rows.map((r) => {
          const btn = renderRemedyButton(ctx, r, errors);
          if (btn) btn.setAttribute("aria-label", `${btn.textContent}: ${r.repo}`);
          return h("li", { class: "model-row" },
            h("div", { class: "model-row-top" },
              h("div", {},
                h("a", { class: "model-title", href: `#/model?id=${r.id}` }, r.repo),
                h("div", { class: "mt-1" },
                  (r.reasons || []).length === 0
                    ? h("p", { class: "page-subtitle m-0 text-ok" }, "Verified and healthy.")
                    : r.reasons.map((x) =>
                      h("p", { class: `page-subtitle m-0 ${x.level === "bad" ? "text-bad" : x.level === "warn" ? "text-warn" : ""}` }, x.text)))),
              btn));
        })));
  }

  const fleetJobRow = (label, action, desc) =>
    h("li", { class: "model-row sorting-row" },
      h("div", {}, h("strong", {}, label), h("p", { class: "page-subtitle m-0" }, desc)),
      ctx.starterButton(label, { action }, errors, false));

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Archive Health"),
        h("p", { class: "page-subtitle" },
          totalIssues === 0
            ? `All ${countLabel(models.length, "archive", "archives")} passed current health checks.`
            : `${totalIssues} of ${countLabel(models.length, "archive", "archives")} ${totalIssues === 1 ? "needs" : "need"} attention.`)),
      h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),

    h("div", { class: "stat-grid" },
      stat("Checked in full", `${counts.verified} of ${counts.all}`, "Verified byte-for-byte against manifests"),
      stat("With second copy", `${counts.second_copy} of ${counts.all}`, "Drive or private HF backup recorded"),
      stat("Originals gone", String(counts.gone), "Upstream repository deleted or private"),
      stat("Unfinished", String(counts.unfinished), "Paused or interrupted uploads")),

    errors,

    renderBucket("Needs Help", bad, "bad"),
    renderBucket("At Risk", risky, "warn"),

    h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, "Fleet Checks"),
        badge("Runs via Transfers queue", "neutral")),
      h("ul", { class: "model-list" },
        fleetJobRow("Quick scan", "scan", "Verifies that every Telegram message and part size is intact without downloading model weights."),
        fleetJobRow("Look up originals", "check", "Checks Hugging Face for upstream availability and revision changes across your vault."),
        fleetJobRow("Fill missing details", "enrich", "Captures saved model cards and technical specs for earlier archives."))),

    renderBucket("Healthy & Monitored", fine, "ok"),
  ];
}

function stat(label, value, note) {
  return h("div", { class: "stat-cell" },
    h("span", { class: "stat-label" }, label),
    h("span", { class: "stat-value num" }, value),
    h("span", { class: "stat-note" }, note));
}

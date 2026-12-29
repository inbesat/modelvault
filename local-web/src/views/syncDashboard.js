import { fetchLocalOutbox } from "../api.js";
import { badge, h, kv, noticeBox, shortDate, shortHash } from "../components/ui.js";

export async function renderSyncDashboardView(ctx) {
  const data = await fetchLocalOutbox();
  const c = data.counts || {};
  const syncErrors = h("div", { role: "alert" });

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Synchronization & Local Outbox"),
        h("p", { class: "page-subtitle" },
          "Multi-PC synchronization currently runs via your private Telegram channel & storage group. Supabase cloud sync remains on hold.")),
      badge("Cloud Sync: On Hold (E1–E6)", "warn")),

    noticeBox({
      tone: "info",
      title: "Supabase Cloud Sync Is On Hold Pending Milestones E1–E6",
      body: "No remote Supabase session or background cloud worker is active. Local archive and verification facts continue writing cleanly into vault.db's sanitized sync_outbox foundation without affecting local or Telegram operations.",
      actions: [
        data.telegram_connected && ctx.starterButton("Sync Telegram channel now", { action: "sync" }, syncErrors, true),
        h("a", { class: "btn sm", href: "#/vault" }, "Open Local Vault"),
      ].filter(Boolean),
    }),

    syncErrors,

    h("div", { class: "stat-grid" },
      stat("Telegram Channel Sync", data.telegram_connected ? "Ready" : "Not setup", "Active multi-PC sync path"),
      stat("Outbox Queued", c.pending || 0, "Sanitized local events held offline"),
      stat("Outbox Published", c.done || 0, "Synced to cloud"),
      stat("Manifest v2 Snapshots", c.v2_archives || 0, `${c.legacy_v1_archives || 0} legacy v1 archives`)),

    h("div", { class: "panel mb-3" },
      h("div", { class: "section-head" },
        h("h2", {}, "Sync Boundary & Device Identity"),
        badge("Read-only local inspection", "neutral")),
      h("div", { class: "kv-grid" },
        kv("local_identity.device_id", shortHash(data.local_device_id, 18)),
        kv("Telegram channel sync", data.telegram_connected ? "Configured" : "Not configured"),
        kv("Cloud Sync contract", data.cloud_sync.status_label),
        kv("Outbox conflicts (dead)", String(c.dead || 0)))),

    h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, `Local Outbox Log (${(data.rows || []).length})`)),
      (data.rows || []).length === 0
        ? h("div", { class: "panel" },
          h("h3", {}, "No rows in sync_outbox yet"),
          h("p", { class: "page-subtitle" }, "Archive, import, verify, or repair a Manifest v2 model in Local Vault to inspect its sanitized outbox record."))
        : h("div", { class: "table-wrap" },
          h("table", {},
            h("thead", {},
              h("tr", {},
                h("th", {}, "Operation"),
                h("th", {}, "Model / Archive"),
                h("th", {}, "DB State"),
                h("th", {}, "Idempotency Key"),
                h("th", { class: "td-num" }, "Attempts"),
                h("th", {}, "Created"))),
            h("tbody", {},
              data.rows.map((r) =>
                h("tr", {},
                  h("td", { class: "mono text-strong" }, `${r.entity_kind}.${r.operation}`),
                  h("td", {},
                    r.repo
                      ? h("a", { href: `#/model?id=${r.local_model_id}` }, `${r.repo} @ ${r.commit_short}`)
                      : h("span", { class: "mono" }, shortHash(r.entity_id, 12))),
                  h("td", {}, badge(r.state, r.state === "done" ? "ok" : r.state === "dead" ? "bad" : "info")),
                  h("td", { class: "mono" }, shortHash(r.idempotency_key, 18)),
                  h("td", { class: "td-num" }, String(r.attempts)),
                  h("td", {}, shortDate(r.created_at)))))))),
  ];
}

function stat(label, value, note) {
  return h("div", { class: "stat-cell" },
    h("span", { class: "stat-label" }, label),
    h("span", { class: "stat-value num" }, String(value)),
    h("span", { class: "stat-note" }, note));
}

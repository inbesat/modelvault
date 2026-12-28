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
          "Live telemetry from vault.db (local_identity and sync_outbox) alongside current sync boundaries.")),
      badge("Cloud Sync: Pending E1–E6", "warn")),

    noticeBox({
      tone: "info",
      title: "Cloud Synchronization is Disabled Pending Milestones E1–E6",
      body: "No remote Supabase session or cloud push/pull worker is active. Local v2 archive and verification events are recorded safely into vault.db's sanitized sync_outbox without blocking local vault operations.",
      actions: [
        data.telegram_connected && ctx.starterButton("Sync Telegram channel now", { action: "sync" }, syncErrors, true),
        h("a", { class: "btn sm", href: "#/vault" }, "Open Local Vault"),
      ].filter(Boolean),
    }),

    syncErrors,

    h("div", { class: "stat-grid" },
      stat("Outbox pending", c.pending || 0, "Sanitized local rows awaiting future E3 worker"),
      stat("Outbox done", c.done || 0, "Published rows"),
      stat("Outbox dead", c.dead || 0, "Conflict/rejected rows"),
      stat("Local snapshots", c.v2_archives || 0, `${c.legacy_v1_archives || 0} legacy v1 (local-only in E)`)),

    h("div", { class: "panel mb-3" },
      h("div", { class: "section-head" },
        h("h2", {}, "Local Identity & Sync Boundary"),
        badge("Read-only inspection", "neutral")),
      h("div", { class: "kv-grid" },
        kv("local_identity.device_id", data.local_device_id),
        kv("Telegram channel connection", data.telegram_connected ? "Configured" : "Not configured"),
        kv("Cloud Sync status", data.cloud_sync.status_label),
        kv("Channel-based multi-PC sync", "Available (`Sync Telegram channel` / `modelvault sync`)"))),

    h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, `Local Outbox Queue (${(data.rows || []).length})`)),
      (data.rows || []).length === 0
        ? h("div", { class: "panel" },
          h("h3", {}, "No rows in sync_outbox yet"),
          h("p", { class: "page-subtitle" }, "Archive, import, verify, or repair a Manifest v2 model in Local Vault to inspect its sanitized outbox entry here."))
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
                  h("td", { class: "mono" }, r.idempotency_key),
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

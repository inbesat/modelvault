import { badge, h, noticeBox } from "../components/ui.js";

export function renderSharedCatalogueView(isDetail = false) {
  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, isDetail ? "Shared Model Detail" : "Shared Catalogue"),
        h("p", { class: "page-subtitle" },
          "Multi-PC workspace discovery backed by PostgreSQL RLS and local shared_entity_cache.")),
      badge("Pending Milestones E1–E6", "warn")),

    noticeBox({
      tone: "info",
      title: "Shared Cloud Catalogue is not active in this build",
      body: "No synthetic demo records are displayed in the connected application. Synchronized shared catalogue browsing requires finishing Milestone E0 reconciliation (docs/architecture/SYNC_CONTRACT.md) and implementing Milestones E1–E5.",
      actions: [
        h("a", { class: "btn primary sm", href: "#/vault" }, "Open Local Vault"),
        h("a", { class: "btn sm", href: "#/sync" }, "Inspect Local Outbox"),
      ],
    }),

    h("div", { class: "panel" },
      h("h2", { class: "mb-2" }, "Available Today Across Multiple PCs"),
      h("p", { class: "page-subtitle" },
        "You can sync models across computers using the same private Telegram channel today via Sync Telegram channel in Local Vault (or `python modelvault.py sync` in the terminal)."),
      h("p", { class: "page-subtitle mt-2" },
        "Cloud PostgreSQL metadata synchronization, Supabase authentication, workspace selection, and read-only shared cache views remain explicitly deferred so unfinished E0 contracts are never faked.")),
  ];
}

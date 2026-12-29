import { badge, h, noticeBox } from "../components/ui.js";

export function renderSharedCatalogueView(isDetail = false) {
  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, isDetail ? "Shared Model Detail" : "Shared Catalogue"),
        h("p", { class: "page-subtitle" },
          "Multi-PC workspace discovery backed by PostgreSQL RLS and local shared_entity_cache.")),
      badge("On Hold · Milestones E1–E6", "warn")),

    noticeBox({
      tone: "info",
      title: "Shared Cloud Catalogue Is Explicitly On Hold",
      body: "Per owner architectural direction, Supabase authentication and cloud sync (Milestones E1–E6) are paused so multi-PC reliability remains focused on direct Telegram synchronization.",
      actions: [
        h("a", { class: "btn primary sm", href: "#/vault" }, "Open Local Vault"),
        h("a", { class: "btn sm", href: "#/pc" }, "Manage Telegram Sync"),
      ],
    }),

    h("div", { class: "panel" },
      h("h2", { class: "mb-2" }, "Cross-PC Discovery Available Today"),
      h("p", { class: "page-subtitle" },
        "Models archived on one PC synchronize automatically to another PC sharing the same Telegram login using Sync Telegram channel (plus category topic sync when using the private ModelVault storage group)."),
      h("p", { class: "page-subtitle mt-2" },
        "No fake cloud records are displayed here; this view activates when E1–E6 backend endpoints are implemented.")),
  ];
}

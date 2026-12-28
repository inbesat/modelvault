import { fetchLocalVault, fetchPublishing, openGithubSetup, openTelegramSetup } from "../api.js";
import { badge, h, kv, noticeBox } from "../components/ui.js";

export async function renderOnboardingView(ctx) {
  const [vault, pub] = await Promise.all([
    fetchLocalVault(),
    fetchPublishing().catch((e) => ({ ready: false, problem: e.message })),
  ]);
  ctx.setVaultSummary(vault);

  const tgStatus = h("p", { class: "page-subtitle", role: "status" });
  const ghStatus = h("p", { class: "page-subtitle", role: "status" });

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Setup & Connections"),
        h("p", { class: "page-subtitle" }, "Configure local Telegram storage and GitHub public publishing on this computer. Cloud workspace sync setup awaits Milestones E1–E5.")),
      h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),

    h("div", { class: "split-grid" },
      h("div", { class: "panel" },
        h("div", { class: "section-head" },
          h("h2", {}, "1 · Telegram Archive Channel"),
          badge(vault.connected ? "Connected" : "Not configured", vault.connected ? "ok" : "warn")),
        h("p", { class: "page-subtitle mb-2" },
          "Links ModelVault on this PC directly to your private Telegram channel via localhost setup without exposing credentials to any public website."),
        h("div", { class: "kv-grid mb-3" },
          kv("Local device UUID", vault.local_device_id),
          kv("Setup command", "python modelvault.py setup --web")),
        h("div", { class: "page-actions" },
          h("button", {
            type: "button",
            class: vault.connected ? "" : "primary",
            onclick: async () => {
              try {
                await openTelegramSetup();
                tgStatus.textContent = "Telegram setup page opened in a browser tab.";
              } catch (e) {
                tgStatus.textContent = e.message;
              }
            },
          }, vault.connected ? "Re-open Telegram setup page" : "Open Telegram setup page")),
        tgStatus),

      h("div", { class: "panel" },
        h("div", { class: "section-head" },
          h("h2", {}, "2 · Public GitHub Publishing"),
          badge(pub.ready ? "Configured" : "Not configured", pub.ready ? "ok" : "neutral")),
        h("p", { class: "page-subtitle mb-2" },
          "Optional repository & fine-grained PAT (encrypted via Windows DPAPI) used by `publish` and the public download site."),
        h("div", { class: "kv-grid mb-3" },
          kv("Configured repo", pub.repo || "None"),
          kv("Setup command", "python modelvault.py setup --github")),
        h("div", { class: "page-actions" },
          h("button", {
            type: "button",
            onclick: async () => {
              try {
                await openGithubSetup();
                ghStatus.textContent = "GitHub publishing setup page opened in a browser tab.";
              } catch (e) {
                ghStatus.textContent = e.message;
              }
            },
          }, pub.ready ? "Change GitHub repo or key" : "Set up GitHub publishing")),
        ghStatus)),

    h("section", { class: "section" },
      noticeBox({
        tone: "info",
        title: "3 · Cloud Workspace Sign-In & Device Registration (Pending Milestones E1–E5)",
        body: "Supabase authentication, workspace selection, pre-existing outbox approval, and cloud sync enablement remain deferred pending completion of the E0 architecture contract and backend HTTP endpoints.",
      })),
  ];
}

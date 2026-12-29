import { fetchStatus, openGithubSetup, openTelegramSetup } from "../api.js";
import { badge, h, kv, noticeBox, openConfirmDialog, shortDate, shortHash } from "../components/ui.js";

const TG_LABELS = {
  ready: ["Connected", "ok"],
  not_set_up: ["Not set up", "warn"],
  no_login: ["Login missing", "warn"],
  unreadable: ["Settings unreadable", "bad"],
};

export async function renderPcView(ctx) {
  const s = await fetchStatus();
  const errors = h("div", { role: "alert" });
  const setupStatus = h("p", { class: "page-subtitle", role: "status" });

  const tgState = s.telegram?.state || "not_set_up";
  const [tgText, tgTone] = TG_LABELS[tgState] || ["Unknown", "neutral"];
  const tgReady = tgState === "ready";
  const groupReady = Boolean(s.group?.ready);

  const kitFolder = h("input", { type: "text", id: "pc-kit-folder", placeholder: "E:\\ModelVault-RecoveryKit", autocomplete: "off", spellcheck: "false" });
  const importFolder = h("input", { type: "text", id: "pc-import-folder", placeholder: "E:\\ModelVault-RecoveryKit\\...", autocomplete: "off", spellcheck: "false" });

  const groupBtn = h("button", {
    type: "button",
    class: groupReady ? "" : "primary",
    "data-starts": "1",
    onclick: () => {
      if (groupReady) {
        ctx.runJob({ action: "group" }, errors);
      } else {
        openConfirmDialog({
          title: "Create private \"ModelVault storage\" group?",
          description: "Creates a private Telegram forum group with a topic for each model category and repairs missing topics cleanly. Your existing archive channel stays intact.",
          confirmLabel: "Create storage group",
          onConfirm: () => ctx.runJob({ action: "group" }, errors),
        });
      }
    },
  }, groupReady ? "New invite link & check topics" : "Create storage group");

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "This PC & Setup"),
        h("p", { class: "page-subtitle" }, "Local runtime diagnostics, Telegram channel & storage group setup, GitHub publishing credentials, and recovery kits.")),
      badge(`ModelVault ${s.version}`, "neutral")),

    !s.catalogue?.ok && noticeBox({ tone: "bad", title: "Local catalogue warning", body: s.catalogue?.detail }),
    !tgReady && noticeBox({
      tone: "warn",
      title: `Telegram: ${tgText}`,
      body: s.telegram?.detail || "Run localhost Telegram setup to connect your personal account and archive channel.",
      actions: [h("button", {
        type: "button",
        class: "primary sm",
        onclick: async () => {
          try {
            await openTelegramSetup();
            setupStatus.textContent = "Telegram setup opened in your browser.";
          } catch (e) {
            setupStatus.textContent = e.message;
          }
        },
      }, "Open Telegram setup")],
    }),

    h("div", { class: "stat-grid" },
      stat("Runtime", `v${s.version}`, `Python ${s.python}`),
      stat("Telegram", tgText, tgReady ? "Channel & group sync ready" : "Requires local login"),
      stat("Storage Group", groupReady ? "Ready" : "Not created", groupReady ? "Topics per category active" : "Single channel mode"),
      stat("Public Publishing", s.publishing ? "Configured" : "Not configured", s.publishing ? "GitHub PAT saved locally" : "Optional GitHub releases")),

    h("div", { class: "split-grid" },
      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Connections & Storage Group"),
            badge(tgText, tgTone)),
          errors,
          h("ul", { class: "model-list" },
            h("li", { class: "model-row sorting-row" },
              h("div", {}, h("strong", {}, "Test connections (doctor)"), h("p", { class: "page-subtitle m-0" }, "Checks SQLite catalogue, disk headroom, Telegram session, channel permissions, and Hugging Face connectivity.")),
              ctx.starterButton("Run diagnostics", { action: "doctor" }, errors, false)),
            tgReady && h("li", { class: "model-row sorting-row" },
              h("div", {}, h("strong", {}, "Sync Telegram channel"), h("p", { class: "page-subtitle m-0" }, `Reads manifests stored by other computers.${s.last_sync ? ` Last sync: ${shortDate(s.last_sync)}.` : ""}`)),
              ctx.starterButton("Sync now", { action: "sync" }, errors, false)),
            tgReady && h("li", { class: "model-row sorting-row" },
              h("div", {},
                h("strong", {}, groupReady ? "Private Storage Group" : "Create Private Storage Group"),
                h("p", { class: "page-subtitle m-0" }, groupReady
                  ? "Generates a fresh limited-use Telegram invite link and recreates any missing category topics."
                  : "Creates a private Telegram group with category topics (Chat, Coding, Vision, Uncensored, etc.) alongside your archive channel.")),
              groupBtn)),
          ctx.busyNote("Testing the connections"),
          h("div", { class: "page-actions mt-3" },
            h("button", {
              type: "button",
              onclick: async () => {
                try {
                  await openTelegramSetup();
                  setupStatus.textContent = "Telegram setup page opened in a browser tab.";
                } catch (e) {
                  setupStatus.textContent = e.message;
                }
              },
            }, tgReady ? "Change Telegram setup" : "Set up Telegram"),
            h("button", {
              type: "button",
              onclick: async () => {
                try {
                  await openGithubSetup();
                  setupStatus.textContent = "GitHub publishing setup page opened in a browser tab.";
                } catch (e) {
                  setupStatus.textContent = e.message;
                }
              },
            }, s.publishing ? "Change GitHub publishing" : "Set up GitHub publishing")),
          setupStatus),

        h("div", { class: "panel mt-3" },
          h("div", { class: "section-head" },
            h("h2", {}, "Machine & Privacy Summary"),
            badge("Read-only", "neutral")),
          h("div", { class: "kv-grid" },
            kv("Local Device UUID", shortHash(s.device, 16)),
            kv("Catalogue Schema", `Version ${s.catalogue?.version ?? "unknown"}`),
            kv("Server Origin", "http://127.0.0.1 (loopback only)"),
            kv("Cloud Sync", "On Hold (Pending E1–E6)")))),

      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Offline Recovery Kit"),
            badge("No model weights", "neutral")),
          h("p", { class: "page-subtitle mb-3" }, "Exports canonical JSON archive manifests and SHA-256 checksums so you can rebuild your catalogue even if both this PC and Telegram history messages are lost."),
          h("div", { class: "field mb-2" }, h("label", { for: "pc-kit-folder" }, "Destination folder to save recovery kit"), kitFolder),
          ctx.starterButton("Save recovery kit", () => ({ action: "kit", folder: kitFolder.value }), errors, true),
          h("hr", { class: "rule-divider" }),
          h("div", { class: "field mb-2" }, h("label", { for: "pc-import-folder" }, "Import existing recovery kit folder or manifest"), importFolder),
          ctx.starterButton("Import recovery kit", () => ({ action: "import", folder: importFolder.value }), errors, false),
          ctx.busyNote("Saving a recovery kit")))),
  ];
}

function stat(label, value, note) {
  return h("div", { class: "stat-cell" },
    h("span", { class: "stat-label" }, label),
    h("span", { class: "stat-value num" }, value),
    h("span", { class: "stat-note" }, note));
}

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
          description: "Makes a private Telegram group with a topic for each category. Your channel stays as it is.",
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
        h("p", { class: "page-subtitle" }, "Your connections, the storage group, publishing and recovery kits.")),
      badge(`ModelVault ${s.version}`, "neutral")),

    !s.catalogue?.ok && noticeBox({ tone: "bad", title: "Problem with the list of models", body: s.catalogue?.detail }),
    !tgReady && noticeBox({
      tone: "warn",
      title: `Telegram: ${tgText}`,
      body: s.telegram?.detail || "Open the setup to connect your Telegram account and channel.",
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
      stat("ModelVault", s.version, `Python ${s.python}`),
      stat("Telegram", tgText, tgReady ? "Channel ready" : "Log in to store models"),
      stat("Storage Group", groupReady ? "Ready" : "Not created", groupReady ? "A topic for each category" : "Everything goes to the channel"),
      stat("Public Publishing", s.publishing ? "Configured" : "Not configured", s.publishing ? "GitHub key saved on this PC" : "Optional")),

    h("div", { class: "split-grid" },
      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Connections & Storage Group"),
            badge(tgText, tgTone)),
          errors,
          h("ul", { class: "model-list" },
            h("li", { class: "model-row sorting-row" },
              h("div", {}, h("strong", {}, "Test the connections"), h("p", { class: "page-subtitle m-0" }, "Checks the list of models, free disk space, Telegram and Hugging Face.")),
              ctx.starterButton("Test now", { action: "doctor" }, errors, false)),
            tgReady && h("li", { class: "model-row sorting-row" },
              h("div", {}, h("strong", {}, "Sync Telegram channel"), h("p", { class: "page-subtitle m-0" }, `Adds models that other PCs stored.${s.last_sync ? ` Last sync: ${shortDate(s.last_sync)}.` : ""}`)),
              ctx.starterButton("Sync now", { action: "sync" }, errors, false)),
            tgReady && h("li", { class: "model-row sorting-row" },
              h("div", {},
                h("strong", {}, groupReady ? "Private Storage Group" : "Create Private Storage Group"),
                h("p", { class: "page-subtitle m-0" }, groupReady
                  ? "Makes a new invite link and adds any missing topics."
                  : "Makes a private Telegram group with a topic for each category, next to your channel.")),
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
            h("h2", {}, "About this PC"),
            badge("Read-only", "neutral")),
          h("div", { class: "kv-grid" },
            kv("This PC's ID", shortHash(s.device, 16)),
            kv("List version", String(s.catalogue?.version ?? "Unknown")),
            kv("This page", "Opens on this PC only")))),

      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Recovery kit"),
            badge("No model weights", "neutral")),
          h("p", { class: "page-subtitle mb-3" }, "Saves the list of files, checksums and Telegram messages, so another PC can find and restore your models. It has no models in it, so keep the Telegram channel."),
          h("div", { class: "field mb-2" }, h("label", { for: "pc-kit-folder" }, "Folder to save it in"), kitFolder),
          ctx.starterButton("Save recovery kit", () => ({ action: "kit", folder: kitFolder.value }), errors, true),
          h("hr", { class: "rule-divider" }),
          h("div", { class: "field mb-2" }, h("label", { for: "pc-import-folder" }, "Folder of a kit you saved before"), importFolder),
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

import { fetchLocalVault, fetchPublishing, openTelegramSetup, setMark } from "../api.js";
import {
  archiveStateBadge,
  badge,
  countLabel,
  h,
  humanBytes,
  noticeBox,
  partStrip,
  shortHash,
  showToast,
} from "../components/ui.js";

const ORIGINAL_COPY = {
  live: ["Original online", "ok"],
  changed: ["Original changed", "warn"],
  gone: ["Original gone or private", "warn"],
  unknown: ["Original check inconclusive", "neutral"],
};

function syncTagForModel(m) {
  if (m.manifest_version === 1) return badge("Legacy v1 · local-only", "neutral");
  if (m.status === "incomplete") return badge("Draft · not sealed", "neutral");
  if (m.outbox_state === "done") return badge("Outbox done", "ok");
  if (m.outbox_state === "dead") return badge("Outbox conflict (dead)", "bad");
  if (m.outbox_state === "pending" || m.outbox_state === "in_flight") return badge("Local outbox pending", "info");
  return null;
}

export async function renderVaultView(ctx) {
  const vault = await fetchLocalVault();
  ctx.setVaultSummary(vault);

  let filter = "all";
  let search = "";

  const linkInput = h("input", {
    type: "text",
    id: "vault-hf-link",
    placeholder: "https://huggingface.co/owner/model-name",
    autocomplete: "off",
    spellcheck: "false",
  });

  const syncErrors = h("div", { role: "alert" });
  const listWrap = h("div");
  const filterTabs = h("div", { class: "tabs", role: "group", "aria-label": "Filter local archives" });

  function buildTabs() {
    const items = [
      ["all", `All (${vault.models.length})`],
      ["verified", "Verified"],
      ["stored", "Stored"],
      ["damaged", "Damaged"],
      ["incomplete", "Incomplete"],
    ];
    filterTabs.replaceChildren(
      ...items.map(([id, label]) =>
        h("button", {
          type: "button",
          class: "tab-btn",
          "aria-pressed": String(filter === id),
          onclick: () => {
            filter = id;
            buildTabs();
            redrawList();
          },
        }, label)
      )
    );
  }

  function redrawList() {
    const q = search.trim().toLowerCase();
    const visible = vault.models
      .slice()
      .reverse()
      .filter((m) => (filter === "all" || m.status === filter))
      .filter((m) =>
        !q ||
        [m.repo, m.family, m.architecture, m.license, ...(m.formats || []), ...(m.quantizations || []), ...(m.weights || [])]
          .join(" ").toLowerCase().includes(q) ||
        String(m.id) === q ||
        (m.archive_id && m.archive_id.toLowerCase().includes(q))
      );

    if (visible.length === 0) {
      listWrap.replaceChildren(
        h("div", { class: "panel" },
          h("h3", {}, vault.models.length === 0 ? "No models in this PC's vault yet" : "No matching local archives"),
          h("p", { class: "page-subtitle" },
            vault.models.length === 0
              ? (vault.connected
                ? "Paste a Hugging Face link above to archive a model, or sync your Telegram channel if another PC already stored models."
                : "Connect Telegram to start archiving models from Hugging Face into your private channel.")
              : "Clear the search/filter controls above to view all local archives."))
      );
      return;
    }

    listWrap.replaceChildren(
      h("ul", { class: "model-list", id: "vault-models-list" },
        visible.map((m) => {
          const orig = m.original && ORIGINAL_COPY[m.original.kind];
          const syncBadge = syncTagForModel(m);
          const unfinished = m.status === "incomplete";
          const uploaded = typeof m.uploaded === "number" ? m.uploaded : (m.parts || []).reduce((a, b) => a + b, 0);
          return h("li", { class: "model-row", "data-model": String(m.id) },
            h("div", { class: "model-row-top" },
              h("div", { class: "badges" },
                badge(`Local #${m.id}`, "neutral"),
                h("a", { class: "model-title", href: `#/model?id=${m.id}` }, m.repo)),
              h("div", { class: "badges model-status-badges" },
                syncBadge,
                archiveStateBadge(m.status),
                unfinished && ctx.starterButton("Resume Upload", { action: "continue", id: m.id }, syncErrors, true))),
            partStrip(m, false),
            h("div", { class: "facts" },
              h("span", { class: "num" }, unfinished ? `${humanBytes(uploaded)} of ${humanBytes(m.size)} uploaded` : humanBytes(m.size)),
              m.family && badge(m.family, "neutral"),
              m.formats?.length > 0 && h("span", {}, [...m.formats, ...m.quantizations].join(" · ")),
              m.manifest_version && h("span", { class: "mono" }, `Manifest v${m.manifest_version}`),
              h("span", { class: "mono" }, `commit ${shortHash(m.commit, 8)}`),
              orig && badge(orig[0], orig[1]),
              m.copies.length > 0 && h("span", {}, `${countLabel(m.copies.length, "second copy", "second copies")} (local only)`),
              m.important && badge("Important", "ok")));
        }))
    );

    if (visible.length > 0 && vault.publishing_ready) {
      fetchPublishing().then((pub) => {
        if (!pub || !Array.isArray(pub.public)) return;
        for (const id of pub.public) {
          const row = listWrap.querySelector(`.model-row[data-model="${id}"] .model-status-badges`);
          if (row && !row.querySelector("[data-public-badge]")) {
            row.append(h("span", { class: "badge ok", "data-public-badge": "1" }, "Public on GitHub"));
          }
        }
      }).catch(() => {});
    }
  }

  buildTabs();
  redrawList();

  const savedRepos = new Set(vault.models.map((m) => m.repo));
  const wantedMarks = Object.keys(vault.marks || {}).filter((r) => !savedRepos.has(r));

  function telegramConnectBanner() {
    const statusLine = h("p", { class: "page-subtitle", role: "status" });
    const btn = h("button", {
      type: "button",
      class: "primary",
      onclick: async () => {
        btn.disabled = true;
        try {
          await openTelegramSetup();
          statusLine.textContent = "A Telegram setup page is opening in your browser. Return to this tab once setup completes.";
          const onReturn = () => {
            if (document.hidden) return;
            document.removeEventListener("visibilitychange", onReturn);
            if (statusLine.isConnected) ctx.refresh();
          };
          document.addEventListener("visibilitychange", onReturn);
        } catch (e) {
          statusLine.textContent = e.message;
        } finally {
          btn.disabled = false;
        }
      },
    }, "Connect Telegram");
    return h("div", { class: "panel mb-3" },
      h("div", { class: "model-row-top" },
        h("div", {},
          h("h2", {}, "Telegram isn't connected on this PC yet"),
          h("p", { class: "page-subtitle" }, "Run the local Telegram setup page once to link your private archive channel."),
          statusLine),
        btn));
  }

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Local Vault"),
        h("p", { class: "page-subtitle" }, "Authoritative local archives in vault.db and your private Telegram channel. Works directly on this PC.")),
      h("div", { class: "page-actions" },
        badge(`Telegram: ${vault.connected ? "Connected" : "Not configured"}`, vault.connected ? "ok" : "warn"),
        badge(`Local ID: ${shortHash(vault.local_device_id, 12)}`, "neutral"))),

    !vault.connected
      ? telegramConnectBanner()
      : h("form", {
        class: "panel toolbar",
        onsubmit: (e) => {
          e.preventDefault();
          const val = linkInput.value.trim();
          if (!val) return;
          location.hash = `#/add?link=${encodeURIComponent(val)}`;
        },
      },
      h("div", { class: "field grow" },
        h("label", { for: "vault-hf-link" }, "Hugging Face model link or owner/repo"),
        linkInput),
      h("button", { type: "submit", class: "primary" }, "Inspect versions")),

    vault.connected && h("div", { class: "panel mb-3" },
      h("div", { class: "model-row-top" },
        h("div", {},
          h("strong", {}, "Telegram Channel Sync"),
          h("p", { class: "page-subtitle m-0" }, "Reads MANIFEST files stored in your Telegram channel from another computer without touching cloud metadata.")),
        ctx.starterButton("Sync Telegram channel", { action: "sync" }, syncErrors, false)),
      syncErrors),

    h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, `Local archives (${vault.models.length})`),
        filterTabs),
      h("div", { class: "toolbar" },
        h("div", { class: "field grow" },
          h("label", { for: "vault-search" }, "Search local archives"),
          h("input", {
            type: "search",
            id: "vault-search",
            placeholder: "Repository, ID, format, licence or file",
            oninput: (e) => {
              search = e.target.value;
              redrawList();
            },
          }))),
      listWrap),

    wantedMarks.length > 0 && h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, "Marked important, not archived yet"),
        badge(`${wantedMarks.length} bookmarked`, "neutral")),
      h("ul", { class: "model-list" },
        wantedMarks.map((repo) =>
          h("li", { class: "model-row" },
            h("div", { class: "model-row-top" },
              h("a", { class: "model-title", href: `#/add?link=${encodeURIComponent(repo)}` }, repo),
              h("div", { class: "badges" },
                h("a", { class: "btn sm", href: `#/add?link=${encodeURIComponent(repo)}` }, "Inspect & store"),
                h("button", {
                  type: "button",
                  class: "sm",
                  onclick: async () => {
                    try {
                      await setMark(repo, false);
                      showToast(`Removed bookmark for ${repo}`);
                      ctx.refresh();
                    } catch (e) {
                      showToast(e.message);
                    }
                  },
                }, "Unmark"))))))),
  ];
}

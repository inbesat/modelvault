import { fetchLocalVault, fetchPublishing, fetchStatus, openTelegramSetup, saveCategory, setMark } from "../api.js";
import {
  archiveStateBadge,
  badge,
  CATEGORIES,
  CATEGORY_KINDS,
  categoryLabel,
  categoryPicker,
  countLabel,
  h,
  humanBytes,
  noticeBox,
  partStrip,
  selectField,
  shortDate,
  shortHash,
  showToast,
  splitRepoTitle,
} from "../components/ui.js";

const ORIGINAL_COPY = {
  live: ["Original online", "ok"],
  changed: ["Original changed", "warn"],
  gone: ["Original gone or private", "warn"],
  unknown: ["Original check inconclusive", "neutral"],
};

const COLLECTIONS = [
  ["", "All archives"],
  ["verified", "Verified"],
  ["stored", "Awaiting checks"],
  ["damaged", "Damaged"],
  ["incomplete", "Unfinished"],
  ["public", "Public on GitHub"],
  ["lost", "Original gone or changed"],
  ["important", "Marked important"],
];

const ORDERS = {
  new: ["Newest first", (a, b) => b.id - a.id],
  name: ["Name", (a, b) => a.repo.localeCompare(b.repo)],
  size: ["Largest first", (a, b) => b.size - a.size],
  checked: ["Longest unchecked first", (a, b) => (a.verified_at || "").localeCompare(b.verified_at || "")],
};

let keptWords = "";
let keptOrder = "new";
let keptFormat = "";

function matchesCollection(m, shelf, publishedSet) {
  if (!shelf) return true;
  if (shelf === "public") return publishedSet.has(m.id);
  if (shelf === "lost") return ["gone", "changed"].includes(m.original?.kind);
  if (shelf === "important") return Boolean(m.important);
  return m.status === shelf;
}

function matchesCategory(m, kind) {
  if (!kind) return true;
  if (kind === "uncensored") return Boolean(m.uncensored);
  return (m.category || "none") === kind;
}

function syncTagForModel(m) {
  if (m.manifest_version === 1) return badge("Legacy v1", "neutral");
  if (m.status === "incomplete") return badge("Draft · not sealed", "neutral");
  if (m.outbox_state === "dead") return badge("Outbox conflict", "bad");
  return null;
}

function vaultStats(models) {
  const stats = { total: models.length, bytes: 0, verified: 0, stored: 0, incomplete: 0, damaged: 0, changed: 0 };
  for (const m of models) {
    if (m.status in stats) stats[m.status]++;
    if (m.status === "stored" || m.status === "verified") stats.bytes += Number(m.size) || 0;
    if (m.original && (m.original.kind === "gone" || m.original.kind === "changed")) stats.changed++;
  }
  return stats;
}

function renderOverview(models) {
  const s = vaultStats(models);
  const ratio = s.total ? Math.round((100 * s.verified) / s.total) : 0;
  const tile = (k, v, sub, href, primary = false) =>
    h("a", { class: `metric${primary ? " primary" : ""}`, href },
      h("span", { class: "metric-k" }, k),
      h("strong", { class: "metric-v" }, String(v)),
      h("span", { class: "metric-sub" }, sub));

  const alerts = [
    s.damaged > 0 && h("a", { href: "#/vault?show=damaged" }, `${countLabel(s.damaged, "damaged archive", "damaged archives")}`),
    s.changed > 0 && h("a", { href: "#/vault?show=lost" }, `${countLabel(s.changed, "upstream model", "upstream models")} gone or changed`),
  ].filter(Boolean);

  return h("div", { class: "overview" },
    h("div", { class: "metrics" },
      tile("Archive Capacity", humanBytes(s.bytes), `${countLabel(s.verified + s.stored, "sealed archive", "sealed archives")}`, "#/vault", true),
      tile("Verified Integrity", s.verified, `${ratio}% of ${s.total} checked in full`, "#/vault?show=verified"),
      tile("Awaiting Verification", s.stored, "Stored in Telegram, unverified", "#/vault?show=stored"),
      tile("Incomplete Drafts", s.incomplete, "Ready for Resume Upload", "#/vault?show=incomplete")),
    alerts.length > 0 && h("div", { class: "attention-bar" },
      h("strong", {}, "Needs attention:"),
      ...alerts.flatMap((el, idx) => (idx === 0 ? [el] : [" · ", el])),
      " · ",
      h("a", { href: "#/health" }, "Open Archive Health")));
}

function renderCategoryTriage(ctx, models) {
  const seen = new Set();
  const unsorted = models.filter((m) => !m.category && !seen.has(m.repo) && seen.add(m.repo));
  if (unsorted.length === 0) return null;

  const problem = h("div", { role: "alert" });
  const saveAll = h("button", { type: "button", class: "primary" }, "Save all categories");
  const pickers = unsorted.map((m) => categoryPicker(`triage-${m.id}`, m.suggested || {}, updateState));

  function updateState() {
    saveAll.disabled = pickers.every((p) => !p.value().category);
  }

  saveAll.addEventListener("click", async () => {
    saveAll.disabled = true;
    problem.replaceChildren();
    try {
      for (const [i, m] of unsorted.entries()) {
        const val = pickers[i].value();
        if (val.category) await saveCategory(m.id, val.category, val.uncensored);
      }
      ctx.refreshQueueNow();
      showToast("Saved categories locally");
      location.hash = "#/vault";
    } catch (e) {
      problem.replaceChildren(noticeBox({ tone: "bad", title: "Could not save category", body: e.message, live: "alert" }));
      updateState();
    }
  });
  updateState();

  return h("section", { class: "section panel" },
    h("div", { class: "section-head" },
      h("div", {},
        h("h2", {}, "Sort Uncategorized Models"),
        h("p", { class: "page-subtitle m-0" }, "Suggestions come from Hugging Face tags and filenames. Confirm or adjust below to route future updates into storage topics.")),
      badge(`${unsorted.length} awaiting category`, "warn")),
    h("ul", { class: "model-list mb-3" },
      unsorted.map((m, idx) =>
        h("li", { class: "model-row sorting-row" },
          h("div", {},
            h("a", { class: "model-title", href: `#/model?id=${m.id}` }, splitRepoTitle(m.repo)),
            h("div", { class: "facts mt-1" },
              m.family && badge(m.family, "neutral"),
              h("span", { class: "num" }, humanBytes(m.size)))),
          h("div", { class: "sorting-controls" }, ...pickers[idx].nodes)))),
    h("div", { class: "page-actions" }, saveAll, h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),
    problem);
}

export async function renderVaultView(ctx, query = new URLSearchParams(), isCurrent = () => true) {
  const vault = await fetchLocalVault();
  if (!isCurrent()) return [];
  const activeCategory = CATEGORY_KINDS.some(([k]) => k === query.get("category")) ? query.get("category") : "";
  const activeShow = COLLECTIONS.some(([k]) => k === query.get("show")) ? query.get("show") : "";
  ctx.setVaultSummary(vault, activeCategory);

  let pcStatus = null;
  if (!vault.connected) {
    pcStatus = await fetchStatus().catch(() => null);
    if (!isCurrent()) return [];
  }

  const formats = [...new Set(vault.models.flatMap((m) => m.formats || []))].sort();
  if (!formats.includes(keptFormat)) keptFormat = "";

  const linkInput = h("input", {
    type: "text",
    id: "vault-hf-link",
    placeholder: "https://huggingface.co/owner/model-name",
    autocomplete: "off",
    spellcheck: "false",
  });

  const searchInput = h("input", {
    type: "search",
    id: "vault-search",
    value: keptWords,
    placeholder: "Repository, ID, format, licence or file",
    oninput: () => {
      keptWords = searchInput.value;
      redrawList(true);
    },
  });

  const syncErrors = h("div", { role: "alert" });
  const listWrap = h("div");
  const resultLine = h("div", { class: "result-line" });
  const resultText = h("span", { role: "status" });
  const resetBtn = h("button", {
    type: "button",
    class: "sm",
    onclick: () => {
      searchInput.value = keptWords = keptFormat = "";
      if (activeShow || activeCategory) location.hash = "#/vault";
      else redrawList(true);
    },
  }, "Clear filters");
  resultLine.append(resultText, resetBtn);

  let publishedSet = new Set();
  let showLimit = 30;
  const moreBtn = h("button", {
    type: "button",
    hidden: true,
    onclick: () => {
      showLimit += 30;
      redrawList(false);
    },
  }, "Show more");

  const collectionField = selectField("vault-collection", "Collection", COLLECTIONS, activeShow, (val) => {
    const p = new URLSearchParams({ ...(val && { show: val }), ...(activeCategory && { category: activeCategory }) }).toString();
    location.hash = p ? `#/vault?${p}` : "#/vault";
  });
  const categoryField = selectField("vault-category", "Category", [["", "All categories"], ...CATEGORY_KINDS], activeCategory, (val) => {
    const p = new URLSearchParams({ ...(activeShow && { show: activeShow }), ...(val && { category: val }) }).toString();
    location.hash = p ? `#/vault?${p}` : "#/vault";
  });
  const formatField = formats.length > 0
    ? selectField("vault-format", "Format", [["", "All formats"], ...formats.map((f) => [f, f])], keptFormat, (val) => {
      keptFormat = val;
      redrawList(true);
    })
    : null;
  const orderField = selectField("vault-order", "Sort order", Object.entries(ORDERS).map(([k, [label]]) => [k, label]), keptOrder, (val) => {
    keptOrder = val;
    redrawList(true);
  });

  function redrawList(resetPage = true) {
    if (resetPage) showLimit = 30;
    const terms = keptWords.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const filtered = vault.models
      .filter((m) => matchesCollection(m, activeShow, publishedSet) && matchesCategory(m, activeCategory))
      .filter((m) => !keptFormat || (m.formats || []).includes(keptFormat))
      .filter((m) => {
        if (terms.length === 0) return true;
        const hay = [
          m.repo, m.commit, m.license, m.family, m.architecture, m.task, m.archive_id,
          categoryLabel(m.category), ...(m.formats || []), ...(m.quantizations || []), ...(m.weights || []),
        ].filter(Boolean).join(" ").toLowerCase();
        return terms.every((t) => hay.includes(t) || String(m.id) === t);
      })
      .sort(ORDERS[keptOrder]?.[1] || ORDERS.new[1]);

    const slice = filtered.slice(0, showLimit);
    moreBtn.hidden = filtered.length <= showLimit;
    resetBtn.hidden = terms.length === 0 && !keptFormat && !activeShow && !activeCategory;
    resultText.textContent = filtered.length === 0
      ? "No matching archives in Local Vault."
      : `Showing ${slice.length} of ${countLabel(filtered.length, "archive", "archives")}`;

    if (slice.length === 0) {
      listWrap.replaceChildren(
        h("div", { class: "panel" },
          h("h3", {}, vault.models.length === 0 ? "Your Local Vault is empty" : "No matching archives"),
          h("p", { class: "page-subtitle" },
            vault.models.length === 0
              ? (vault.connected
                ? "Paste a Hugging Face link above to preserve a model, explore Find Models, or click Sync Telegram channel if another PC already archived models."
                : "Connect Telegram below to begin streaming models directly into your private archive channel.")
              : "Adjust search terms, format, or category filters to inspect saved archives."))
      );
      return;
    }

    listWrap.replaceChildren(
      h("ul", { class: "model-list", id: "vault-models-list" },
        slice.map((m) => {
          const orig = m.original && ORIGINAL_COPY[m.original.kind];
          const syncTag = syncTagForModel(m);
          const unfinished = m.status === "incomplete";
          const uploaded = typeof m.uploaded === "number" ? m.uploaded : (m.parts || []).reduce((a, b) => a + b, 0);
          return h("li", { class: "model-row", "data-model": String(m.id) },
            h("div", { class: "model-row-top" },
              h("div", {},
                h("div", { class: "badges mb-1" },
                  badge(`#${m.id}`, "neutral"),
                  m.category && badge(categoryLabel(m.category), "cat"),
                  m.uncensored && badge("Uncensored", "warn"),
                  syncTag,
                  archiveStateBadge(m.status),
                  publishedSet.has(m.id) && badge("Public on GitHub", "ok"),
                  m.important && badge("Important", "ok")),
                h("a", { class: "model-title", href: `#/model?id=${m.id}` }, splitRepoTitle(m.repo))),
              h("div", { class: "badges" },
                h("span", { class: "model-size-readout" }, humanBytes(m.size)),
                unfinished && ctx.starterButton("Resume Upload", { action: "continue", id: m.id }, syncErrors, true))),
            partStrip(m, false),
            h("div", { class: "facts" },
              h("span", { class: "num" }, unfinished ? `${humanBytes(uploaded)} of ${humanBytes(m.size)} uploaded` : shortDate(m.created)),
              m.family && badge(m.family, "neutral"),
              m.formats?.length > 0 && h("span", {}, [...m.formats, ...m.quantizations].join(" · ")),
              h("span", { class: "mono" }, `commit ${shortHash(m.commit, 8)}`),
              orig && badge(orig[0], orig[1]),
              m.copies.length > 0 && h("span", {}, countLabel(m.copies.length, "second copy", "second copies"))));
        }))
    );
  }

  if (vault.models.length > 0 && vault.publishing_ready) {
    const pubPromise = fetchPublishing().then((pub) => {
      if (!pub || !Array.isArray(pub.public) || !isCurrent()) return;
      publishedSet = new Set(pub.public);
      redrawList(false);
    }).catch(() => {});
    if (activeShow === "public") await pubPromise;
  }

  redrawList(true);

  const savedRepos = new Set(vault.models.map((m) => m.repo));
  const wantedMarks = Object.keys(vault.marks || {}).filter((r) => !savedRepos.has(r));
  const unsortedCount = new Set(vault.models.filter((m) => !m.category).map((m) => m.repo)).size;
  const pageTitle = activeCategory ? categoryLabel(activeCategory) : "Local Vault";

  function telegramSetupCard() {
    const state = pcStatus?.telegram?.state || "not_set_up";
    const statusLine = h("p", { class: "page-subtitle", role: "status" });
    const title = state === "no_login"
      ? "Telegram login session is missing on this PC"
      : state === "unreadable"
        ? "Telegram settings on this PC could not be read"
        : "Telegram isn't connected on this PC yet";
    const btn = h("button", {
      type: "button",
      class: "primary",
      onclick: async () => {
        btn.disabled = true;
        try {
          await openTelegramSetup();
          statusLine.textContent = "Telegram setup opened in a browser tab. Return here once setup finishes.";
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
        h("div", {}, h("h2", {}, title), h("p", { class: "page-subtitle" }, pcStatus?.telegram?.detail || "Run localhost Telegram setup once to link your private channel."), statusLine),
        btn));
  }

  const triagePanel = activeCategory === "none" ? renderCategoryTriage(ctx, vault.models) : null;

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, pageTitle),
        h("p", { class: "page-subtitle" },
          `${countLabel(vault.models.length, "archive", "archives")} across ${countLabel(savedRepos.size, "repository", "repositories")} · authoritative vault.db + private Telegram storage`)),
      h("div", { class: "page-actions" },
        vault.connected && ctx.starterButton("Sync Telegram channel", { action: "sync" }, syncErrors, false),
        h("a", { class: "btn primary", href: "#/find" }, "Find Models"))),

    syncErrors,

    !activeCategory && vault.models.length > 0 && renderOverview(vault.models),

    !activeCategory && !activeShow && unsortedCount > 0 && noticeBox({
      tone: "info",
      title: `${countLabel(unsortedCount, "model has", "models have")} no category assigned`,
      body: "Confirm Hugging Face category suggestions so new archives route neatly into Telegram storage topics.",
      actions: [h("a", { class: "btn sm primary", href: "#/vault?category=none" }, "Sort categories")],
    }),

    triagePanel,

    !activeCategory && (!vault.connected
      ? telegramSetupCard()
      : h("form", {
        class: "panel toolbar",
        onsubmit: (e) => {
          e.preventDefault();
          const val = linkInput.value.trim();
          if (val) location.hash = `#/add?link=${encodeURIComponent(val)}`;
        },
      },
      h("div", { class: "field grow" },
        h("label", { for: "vault-hf-link" }, "Inspect & archive any Hugging Face model"),
        linkInput),
      h("button", { type: "submit", class: "primary" }, "Inspect versions"))),

    (activeCategory !== "none" || unsortedCount === 0) && h("section", { class: "section" },
      vault.models.length > 0 && h("div", { class: "panel mb-2" },
        h("div", { class: "filter-deck" },
          h("div", { class: "field grow" }, h("label", { for: "vault-search" }, "Search Local Vault"), searchInput),
          collectionField,
          categoryField,
          formatField,
          orderField)),
      vault.models.length > 0 && resultLine,
      listWrap,
      h("div", { class: "page-actions mt-3" }, moreBtn)),

    !activeCategory && !activeShow && wantedMarks.length > 0 && h("section", { class: "section" },
      h("div", { class: "section-head" },
        h("h2", {}, "Bookmarked on Hugging Face (not archived yet)"),
        badge(`${wantedMarks.length} marked important`, "neutral")),
      h("ul", { class: "model-list" },
        wantedMarks.map((repo) =>
          h("li", { class: "model-row" },
            h("div", { class: "model-row-top" },
              h("a", { class: "model-title", href: `#/add?link=${encodeURIComponent(repo)}` }, splitRepoTitle(repo)),
              h("div", { class: "badges" },
                h("a", { class: "btn sm primary", href: `#/add?link=${encodeURIComponent(repo)}` }, "Inspect & store"),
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

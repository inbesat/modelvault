import { fetchEvidence, fetchLocalVault, setMark } from "../api.js";
import { badge, countLabel, h, ICONS, selectField, showToast, splitRepoTitle, svgIcon } from "../components/ui.js";

const HUB_URL = "https://huggingface.co";
const brief = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const whole = new Intl.NumberFormat("en");
const EVIDENCE_LABELS = { documented: "Documented", claimed: "Claimed", unclear: "Unclear" };

function copyButton(repo) {
  const link = `${HUB_URL}/${repo}`;
  const statusEl = h("span", { class: "muted-meta", role: "status" });
  let undoTimer = 0;
  const btn = h("button", {
    type: "button",
    class: "sm",
    title: "Copy Hugging Face link",
    "aria-label": `Copy link to ${repo}`,
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(link);
        statusEl.textContent = "Copied";
        btn.replaceChildren(svgIcon(ICONS.tick, 15), "Copied");
        clearTimeout(undoTimer);
        undoTimer = setTimeout(() => {
          if (statusEl.isConnected) statusEl.textContent = "";
          if (btn.isConnected) btn.replaceChildren(svgIcon(ICONS.sheets, 15), "Copy link");
        }, 1800);
      } catch {
        statusEl.textContent = link;
      }
    },
  }, svgIcon(ICONS.sheets, 15), "Copy link");
  return h("span", { class: "copy-group" }, btn, statusEl);
}

function markButton(repo, marks) {
  let important = repo in marks;
  const problemEl = h("span", { class: "text-bad text-sm", role: "alert" });
  const label = () => (important ? "Remove bookmark" : "Bookmark");
  const btn = h("button", {
    type: "button",
    class: "sm",
    onclick: async () => {
      btn.disabled = true;
      problemEl.textContent = "";
      try {
        await setMark(repo, !important);
        important = !important;
        btn.textContent = label();
        showToast(important ? `Bookmarked ${repo}` : `Removed bookmark for ${repo}`);
      } catch (e) {
        problemEl.textContent = e.message;
      } finally {
        btn.disabled = false;
      }
    },
  }, label());
  return [btn, problemEl];
}

function createComparisonDock() {
  const selected = new Map();
  const box = h("div", { class: "panel compare-dock", hidden: true, tabindex: "-1" });
  const jump = h("button", {
    type: "button",
    class: "sm",
    hidden: true,
    onclick: () => {
      box.focus({ preventScroll: true });
      box.scrollIntoView({ block: "start" });
    },
  });

  function syncButtons() {
    for (const btn of document.querySelectorAll("button[data-compare]")) {
      const has = selected.has(btn.dataset.compare);
      btn.setAttribute("aria-pressed", String(has));
      btn.disabled = !has && selected.size >= 3;
      btn.textContent = has ? "Selected" : "Compare";
    }
  }

  function redraw() {
    box.hidden = jump.hidden = selected.size === 0;
    jump.textContent = `Compare (${selected.size}/3) ↑`;
    if (selected.size === 0) {
      box.replaceChildren();
      syncButtons();
      return;
    }
    const items = [...selected.values()];
    const specRow = (label, getter) => h("tr", {},
      h("th", { scope: "row" }, label),
      items.map((m) => h("td", {}, getter(m) || "—")));

    box.replaceChildren(
      h("div", { class: "section-head" },
        h("h2", {}, `Side-by-Side Comparison · ${selected.size} of 3`),
        h("button", {
          type: "button",
          class: "sm",
          onclick: () => {
            selected.clear();
            redraw();
          },
        }, "Clear comparison")),
      h("div", { class: "table-wrap" },
        h("table", { class: "compare-table", "aria-label": "Model comparison" },
          h("thead", {},
            h("tr", {},
              h("th", { scope: "col" }, "Specification"),
              items.map((m) => h("th", { scope: "col" },
                h("a", { href: `#/add?link=${encodeURIComponent(m.repo)}` }, m.repo))))),
          h("tbody", {},
            specRow("Task", (m) => m.kind),
            specRow("Formats", (m) => m.formats.join(", ")),
            specRow("Parameters", (m) => m.meta?.parameters && brief.format(m.meta.parameters)),
            specRow("Context", (m) => m.meta?.context && whole.format(m.meta.context)),
            specRow("Architecture", (m) => m.meta?.architecture),
            specRow("Licence", (m) => m.license),
            specRow("Access", (m) => (m.gated ? "Gated" : "Open")),
            specRow("Downloads", (m) => whole.format(m.downloads)),
            specRow("Likes", (m) => whole.format(m.likes)),
            specRow("Updated", (m) => m.updated),
            specRow("Action", (m) => h("button", {
              type: "button",
              class: "sm",
              "aria-label": `Remove ${m.repo}`,
              onclick: () => {
                selected.delete(m.repo);
                redraw();
              },
            }, "Remove"))))),
      h("p", { class: "page-subtitle mt-2" }, "Select any repository name above to inspect individual files and storage options.")
    );
    syncButtons();
  }

  function toggleButton(m) {
    const btn = h("button", {
      type: "button",
      class: "sm",
      "data-compare": m.repo,
      "aria-label": `Compare ${m.repo}`,
      onclick: async () => {
        if (selected.has(m.repo)) {
          selected.delete(m.repo);
          redraw();
          return;
        }
        if (selected.size >= 3) return;
        selected.set(m.repo, m);
        redraw();
        if (!m.meta && typeof hubFacts === "function") {
          m.meta = (await hubFacts(m.repo, "main").catch(() => ({ facts: {} }))).facts;
          if (selected.get(m.repo) === m && box.isConnected) redraw();
        }
      },
    }, "Compare");
    return btn;
  }

  return { box, jump, toggleButton, syncButtons };
}

export function renderFindView(ctx, query) {
  const wordsInput = h("input", {
    type: "search",
    id: "find-words",
    autocomplete: "off",
    spellcheck: "false",
    value: query.get("words") || "",
    placeholder: "qwen 8b, deepseek, or a Hugging Face URL",
  });

  let sortVal = query.get("sort") || "downloads";
  let formatVal = query.get("gguf") === "1" ? "gguf" : (query.get("format") || "");
  let taskVal = query.get("task") || "";
  let licenseVal = query.get("license") || "";

  const openOnly = h("input", { type: "checkbox", id: "find-open", checked: query.get("open") === "1" });
  const unsavedBox = h("input", { type: "checkbox", id: "find-unsaved", checked: query.get("unsaved") === "1" });
  const ablitBox = h("input", { type: "checkbox", id: "find-abliterated", checked: query.get("abliterated") === "1" });

  const statusLine = h("p", { class: "page-subtitle", role: "status" });
  const vaultProblem = h("div", { role: "alert", hidden: true });
  const listEl = h("ul", { class: "model-list" });
  const moreBtn = h("button", { type: "button", hidden: true }, "Load more");
  const compare = createComparisonDock();

  let searchSession = null;
  let typingTimer = 0;

  async function addEvidence(items) {
    const queue = items.filter(([r]) => r.abliterated);
    const worker = async () => {
      while (queue.length > 0) {
        const [r, node] = queue.shift();
        if (!node.isConnected) return;
        try {
          const { label, evidence } = await fetchEvidence(r.repo);
          if (!node.isConnected) return;
          const slot = node.querySelector(".evidence-slot");
          if (slot) {
            slot.replaceChildren(
              badge(`${EVIDENCE_LABELS[label] || label} evidence`, label === "documented" ? "info" : "neutral"),
              h("span", {}, ` ${evidence.join("; ")}`)
            );
            slot.hidden = false;
          }
        } catch {
          return;
        }
      }
    };
    await Promise.all([worker(), worker(), worker()]);
  }

  function renderResultRow(r, vault, currentSort) {
    const saved = vault && vault.models.find((m) => m.repo === r.repo && m.status !== "incomplete");
    const row = h("li", { class: "model-row" },
      h("div", { class: "model-row-top" },
        h("div", {},
          h("div", { class: "badges mb-1" },
            r.kind && badge(r.kind, "neutral"),
            ...r.formats.map((f) => badge(f, "cat")),
            r.gated && badge("Gated", "warn")),
          h("a", {
            class: "model-title",
            href: `${HUB_URL}/${r.repo}`,
            target: "_blank",
            rel: "noopener noreferrer",
          }, splitRepoTitle(r.repo))),
        h("div", { class: "badges" },
          saved && h("a", { class: "btn sm", href: `#/model?id=${saved.id}` }, `In Vault (#${saved.id})`),
          h("a", {
            class: "btn sm primary",
            href: `#/add?link=${encodeURIComponent(r.repo)}`,
            "aria-label": `Inspect & store ${r.repo}`,
          }, "Store"))),
      h("div", { class: "facts" },
        h("span", { class: "num" }, `${brief.format(r.downloads)} downloads`),
        h("span", { class: "num" }, `${brief.format(r.likes)} likes`),
        currentSort === "newest" ? h("span", {}, `Added ${r.created || "unknown"}`) : h("span", {}, `Updated ${r.updated || "unknown"}`),
        h("span", {}, `Licence: ${r.license || "not stated"}`)),
      r.abliterated && h("p", { class: "quote-box evidence-slot", hidden: true }),
      h("div", { class: "page-actions mt-1" },
        compare.toggleButton(r),
        copyButton(r.repo),
        vault && markButton(r.repo, vault.marks || {})));
    return [r, row];
  }

  async function loadPage() {
    const mine = searchSession;
    moreBtn.disabled = true;
    if (listEl.children.length === 0) statusLine.textContent = "Searching Hugging Face...";

    try {
      const [models, vault] = await Promise.all([
        mine.more(20),
        fetchLocalVault().catch((e) => {
          vaultProblem.hidden = false;
          vaultProblem.textContent = `Local vault read error: ${e.message}`;
          return null;
        }),
      ]);
      if (mine !== searchSession) return;
      if (vault) ctx.setVaultSummary(vault);
      const savedRepos = new Set((vault?.models || []).filter((m) => m.status !== "incomplete").map((m) => m.repo));
      const items = models
        .filter((r) => !(openOnly.checked && r.gated) && !(unsavedBox.checked && savedRepos.has(r.repo)))
        .map((r) => renderResultRow(r, vault, sortVal));
      listEl.append(...items.map(([, node]) => node));
      compare.syncButtons();
      moreBtn.hidden = mine.finished;
      const shown = listEl.children.length;
      statusLine.className = "page-subtitle";
      statusLine.textContent = shown === 0
        ? (mine.finished ? "No public Hugging Face models matched. Try fewer words or clear filters." : "No matches on this page. Load more or change filters.")
        : `${countLabel(shown, "model", "models")} shown${mine.finished ? " (end of results)" : ""}.${ablitBox.checked ? " Abliteration labels summarize what each repo states." : ""}`;
      if (vault) addEvidence(items);
    } catch (e) {
      if (mine !== searchSession) return;
      statusLine.className = "page-subtitle text-bad";
      statusLine.textContent = e.message;
      moreBtn.hidden = false;
    } finally {
      if (mine === searchSession) {
        moreBtn.textContent = statusLine.classList.contains("text-bad") ? "Try again" : "Load more";
        moreBtn.disabled = false;
      }
    }
  }

  function startSearch() {
    clearTimeout(typingTimer);
    if (typeof HubSearch !== "function" || typeof searchWords !== "function") {
      statusLine.className = "page-subtitle text-bad";
      statusLine.textContent = "Hugging Face search module (/search.js) failed to load.";
      return;
    }
    const options = {
      words: searchWords(wordsInput.value),
      sort: sortVal,
      format: formatVal,
      task: taskVal,
      license: licenseVal,
      gguf: formatVal === "gguf",
      abliterated: ablitBox.checked,
    };
    const nextQuery = new URLSearchParams({ words: wordsInput.value.trim(), sort: options.sort });
    if (formatVal) nextQuery.set("format", formatVal);
    if (taskVal) nextQuery.set("task", taskVal);
    if (licenseVal) nextQuery.set("license", licenseVal);
    if (openOnly.checked) nextQuery.set("open", "1");
    if (unsavedBox.checked) nextQuery.set("unsaved", "1");
    if (options.abliterated) nextQuery.set("abliterated", "1");
    history.replaceState(null, "", `#/find?${nextQuery}`);
    searchSession = new HubSearch(options);
    listEl.replaceChildren();
    moreBtn.hidden = true;
    loadPage();
  }

  wordsInput.addEventListener("input", () => {
    clearTimeout(typingTimer);
    typingTimer = setTimeout(() => {
      if (wordsInput.isConnected) startSearch();
    }, 500);
  });
  for (const box of [openOnly, unsavedBox, ablitBox]) box.addEventListener("change", startSearch);
  moreBtn.addEventListener("click", loadPage);

  const sortField = selectField("find-sort", "Order", [
    ["downloads", "Most downloaded"], ["likes", "Most liked"], ["newest", "Newest"], ["updated", "Recently updated"],
  ], sortVal, (v) => { sortVal = v; startSearch(); });
  const formatField = selectField("find-format", "Format", [
    ["", "All formats"], ["gguf", "GGUF"], ["safetensors", "Safetensors"], ["mlx", "MLX"], ["onnx", "ONNX"],
  ], formatVal, (v) => { formatVal = v; startSearch(); });
  const taskField = selectField("find-task", "Task", [
    ["", "All tasks"], ["text-generation", "Text generation"], ["image-text-to-text", "Image + text"],
    ["text-to-image", "Text to image"], ["feature-extraction", "Embeddings"], ["automatic-speech-recognition", "Speech recognition"],
  ], taskVal, (v) => { taskVal = v; startSearch(); });
  const licenseField = selectField("find-license", "Licence", [
    ["", "All licences"], ["apache-2.0", "Apache 2.0"], ["mit", "MIT"], ["bsd-3-clause", "BSD 3-Clause"], ["openrail", "OpenRAIL"],
  ], licenseVal, (v) => { licenseVal = v; startSearch(); });

  const clearBtn = h("button", {
    type: "button",
    class: "sm",
    onclick: () => {
      sortVal = "downloads";
      formatVal = taskVal = licenseVal = "";
      for (const box of [openOnly, unsavedBox, ablitBox]) box.checked = false;
      sortField.querySelector("select").value = "downloads";
      formatField.querySelector("select").value = "";
      taskField.querySelector("select").value = "";
      licenseField.querySelector("select").value = "";
      wordsInput.value = "";
      startSearch();
    },
  }, "Clear filters");

  startSearch();

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Find Models"),
        h("p", { class: "page-subtitle" }, "Search Hugging Face public repositories directly, inspect abliteration evidence, and compare up to three candidates before archiving.")),
      h("div", { class: "page-actions" }, badge("Direct Hugging Face API", "info"), compare.jump)),

    h("form", {
      class: "panel",
      onsubmit: (e) => {
        e.preventDefault();
        startSearch();
      },
    },
    h("div", { class: "toolbar" },
      h("div", { class: "field grow" }, h("label", { for: "find-words" }, "Repository search or link"), wordsInput),
      sortField),
    h("div", { class: "toolbar" }, formatField, taskField, licenseField),
    h("div", { class: "page-actions" },
      h("label", { class: "badge tick-pill", for: "find-open" }, openOnly, "Hide gated"),
      h("label", { class: "badge tick-pill", for: "find-unsaved" }, unsavedBox, "Hide saved"),
      h("label", { class: "badge tick-pill", for: "find-abliterated" }, ablitBox, "Abliterated only"),
      clearBtn)),

    compare.box,
    vaultProblem,
    statusLine,
    h("section", { class: "section" }, listEl, h("div", { class: "page-actions mt-3" }, moreBtn)),
  ];
}

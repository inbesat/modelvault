import { fetchEvidence, fetchLocalVault, setMark } from "../api.js";
import { badge, countLabel, h, ICONS, showToast, svgIcon } from "../components/ui.js";

const HUB_URL = "https://huggingface.co";
const brief = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });
const EVIDENCE_LABELS = { documented: "Documented", claimed: "Claimed", unclear: "Unclear" };

function copyButton(repo) {
  const link = `${HUB_URL}/${repo}`;
  const statusEl = h("span", { class: "muted-meta", role: "status" });
  let undoTimer = 0;
  const iconSlot = svgIcon(ICONS.sheets, 16);
  const btn = h("button", {
    type: "button",
    class: "sm",
    title: "Copy Hugging Face link",
    "aria-label": `Copy link to ${repo}`,
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(link);
        statusEl.textContent = "Copied";
        btn.replaceChildren(svgIcon(ICONS.tick, 16), "Copied");
        clearTimeout(undoTimer);
        undoTimer = setTimeout(() => {
          if (statusEl.isConnected) statusEl.textContent = "";
          if (btn.isConnected) btn.replaceChildren(svgIcon(ICONS.sheets, 16), "Copy link");
        }, 1800);
      } catch {
        statusEl.textContent = link;
      }
    },
  }, iconSlot, "Copy link");
  return h("span", { class: "copy-group" }, btn, statusEl);
}

function markButton(repo, marks) {
  let important = repo in marks;
  const problemEl = h("span", { class: "text-bad text-sm", role: "alert" });
  const label = () => (important ? "Remove important mark" : "Mark important");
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
        showToast(important ? `Marked ${repo} locally` : `Unmarked ${repo}`);
      } catch (e) {
        problemEl.textContent = e.message;
      } finally {
        btn.disabled = false;
      }
    },
  }, label());
  return [btn, problemEl];
}

export function renderFindView(ctx, query) {
  const wordsInput = h("input", {
    type: "search",
    id: "find-words",
    autocomplete: "off",
    spellcheck: "false",
    value: query.get("words") || "",
    placeholder: "e.g. qwen 7b, llama, or a Hugging Face URL",
  });

  const sortSelect = h("select", { id: "find-sort" },
    h("option", { value: "downloads", selected: (query.get("sort") || "downloads") === "downloads" }, "Most downloaded"),
    h("option", { value: "likes", selected: query.get("sort") === "likes" }, "Most liked"),
    h("option", { value: "newest", selected: query.get("sort") === "newest" }, "Newest"),
    h("option", { value: "updated", selected: query.get("sort") === "updated" }, "Recently updated"));

  const ggufBox = h("input", { type: "checkbox", id: "find-gguf", checked: query.get("gguf") === "1" });
  const ablitBox = h("input", { type: "checkbox", id: "find-abliterated", checked: query.get("abliterated") === "1" });

  const statusLine = h("p", { class: "page-subtitle", role: "status" });
  const vaultProblem = h("div", { role: "alert", hidden: true });
  const listEl = h("ul", { class: "model-list" });
  const moreBtn = h("button", { type: "button", hidden: true }, "Load more");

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

  function renderResultRow(r, vault, sortVal) {
    const saved = vault && vault.models.find((m) => m.repo === r.repo && m.status !== "incomplete");
    const row = h("li", { class: "model-row" },
      h("div", { class: "model-row-top" },
        h("a", {
          class: "model-title",
          href: `${HUB_URL}/${r.repo}`,
          target: "_blank",
          rel: "noopener noreferrer",
        }, r.repo),
        h("div", { class: "badges" },
          saved && h("a", { class: "btn sm", href: `#/model?id=${saved.id}` }, `In Local Vault (#${saved.id})`),
          h("a", {
            class: "btn sm primary",
            href: `#/add?link=${encodeURIComponent(r.repo)}`,
            "aria-label": `Inspect & store ${r.repo}`,
          }, "Store"))),
      h("div", { class: "facts" },
        r.kind && h("span", {}, r.kind),
        r.formats.length > 0 && h("span", {}, r.formats.join(", ")),
        h("span", { class: "num" }, `${brief.format(r.downloads)} downloads`),
        h("span", { class: "num" }, `${brief.format(r.likes)} likes`),
        sortVal === "newest" ? h("span", {}, `Added ${r.created || "unknown"}`) : h("span", {}, `Updated ${r.updated || "unknown"}`),
        h("span", {}, `Licence: ${r.license || "not stated"}`),
        r.gated && badge("Gated — accept terms on Hugging Face", "warn")),
      r.abliterated && h("p", { class: "quote-box evidence-slot", hidden: true }),
      h("div", { class: "page-actions mt-1" },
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
      const items = models.map((r) => renderResultRow(r, vault, sortSelect.value));
      listEl.append(...items.map(([, node]) => node));
      moreBtn.hidden = mine.finished;
      const shown = listEl.children.length;
      statusLine.className = "page-subtitle";
      statusLine.textContent = shown === 0
        ? "No public Hugging Face models matched. Try fewer words or clear filters."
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
      sort: sortSelect.value,
      gguf: ggufBox.checked,
      abliterated: ablitBox.checked,
    };
    const nextQuery = new URLSearchParams({ words: wordsInput.value.trim(), sort: options.sort });
    if (options.gguf) nextQuery.set("gguf", "1");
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
  sortSelect.addEventListener("change", startSearch);
  ggufBox.addEventListener("change", startSearch);
  ablitBox.addEventListener("change", startSearch);
  moreBtn.addEventListener("click", loadPage);

  startSearch();

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("h1", {}, "Find Models"),
        h("p", { class: "page-subtitle" }, "Searches public Hugging Face listings directly via web/search.js and checks abliteration evidence via Python without writing catalogue rows.")),
      badge("Live Hugging Face search", "info")),

    h("form", {
      class: "panel toolbar",
      onsubmit: (e) => {
        e.preventDefault();
        startSearch();
      },
    },
    h("div", { class: "field grow" },
      h("label", { for: "find-words" }, "Search every public model on Hugging Face"),
      wordsInput),
    h("div", { class: "field" },
      h("label", { for: "find-sort" }, "Sort order"),
      sortSelect),
    h("label", { class: "badge tick-pill", for: "find-gguf" }, ggufBox, "GGUF only"),
    h("label", { class: "badge tick-pill", for: "find-abliterated" }, ablitBox, "Abliterated only")),

    vaultProblem,
    statusLine,
    h("section", { class: "section" }, listEl, h("div", { class: "page-actions mt-3" }, moreBtn)),
  ];
}

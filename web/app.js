"use strict";

// Everything from a repo is added as text, never as HTML.
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== "string") node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const byId = (id) => document.getElementById(id);
const view = byId("view");

function takeToken() {
  const found = location.hash.match(/^#token=([\w-]+)$/);
  if (found) {
    sessionStorage.setItem("token", found[1]);
    history.replaceState(null, "", "#/");
  }
  return sessionStorage.getItem("token") || "";
}
let token = takeToken();

class Problem extends Error {}

async function api(path, body) {
  const options = { headers: { "X-ModelVault-Token": token } };
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let reply;
  try {
    reply = await fetch(path, options);
  } catch {
    throw new Problem("ModelVault isn't running. Start it again in the terminal with: python modelvault.py web");
  }
  const data = await reply.json();
  if (!reply.ok) throw new Problem(data.error);
  return data;
}

function human(n) {
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (n < 1000) return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
    n /= 1000;
  }
  return `${n.toFixed(2)} TB`;
}

const when = (iso) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const modelLink = (id) => `#/model?id=${id}`;
const addLink = (link) => `#/add?link=${encodeURIComponent(link)}`;

const STATUS = {
  verified: ["Verified", "good"],
  stored: ["Stored, not verified yet", ""],
  incomplete: ["Unfinished", "warn"],
  damaged: ["Damaged", "bad"],
};
const ORIGINAL = {
  live: ["Original still online", ""],
  changed: ["Original has changed", "warn"],
  gone: ["Original gone or private", "warn"],
};

function strip(m, tall) {
  const stored = m.parts.reduce((a, b) => a + b, 0);
  const label = m.status === "incomplete"
    ? `${human(stored)} of ${human(m.size)} is in Telegram so far`
    : `${count(m.parts.length, "part", "parts")} in Telegram`;
  // Joining neighbours keeps very large models readable.
  const group = Math.ceil(m.parts.length / 60) || 1;
  const cells = [];
  for (let i = 0; i < m.parts.length; i += group) {
    const cell = h("i");
    cell.style.flexGrow = m.parts.slice(i, i + group).reduce((a, b) => a + b, 0);
    cells.push(cell);
  }
  if (m.size > stored) {
    const cell = h("i", { class: "missing" });
    cell.style.flexGrow = m.size - stored;
    cells.push(cell);
  }
  return h("div", { class: `strip ${m.status}${tall ? " tall" : ""}`, role: "img", "aria-label": label, title: label }, cells);
}

function word([text, kind]) {
  return h("span", { class: kind }, text);
}

function facts(m) {
  return h("p", { class: "facts" },
    word(STATUS[m.status]),
    h("span", {}, human(m.size)),
    m.original && word(ORIGINAL[m.original.kind]),
    m.copies.length > 0 && h("span", {}, count(m.copies.length, "second copy", "second copies")),
    m.important && h("span", {}, "Marked important"));
}

// ---------------------------------------------------------------- running command

let job = null;
let dismissed = false;
let timer = 0;

function timeLeft(p) {
  if (p.speed < 20_000) return "";     // just started, so any estimate would be nonsense
  const minutes = Math.ceil(p.left / 60);
  const left = minutes < 90 ? `${minutes} min` : `${(minutes / 60).toFixed(1)} hours`;
  return ` at ${human(p.speed)}/s, about ${left} left`;
}

function showJob() {
  const box = byId("job");
  box.hidden = !job || dismissed;
  if (box.hidden) return;
  const running = job.state === "running";
  const p = job.progress;
  const percent = job.state === "done" ? 100 : p ? Math.min(100, (100 * p.done) / p.total) : 0;
  byId("job-title").textContent = job.title;
  byId("job-stop").hidden = !running;
  byId("job-close").hidden = running;
  byId("job-bar").hidden = !p || !(running || job.state === "done");
  byId("job-bar").setAttribute("aria-valuenow", percent.toFixed(0));
  byId("job-fill").style.width = `${percent}%`;
  byId("job-numbers").textContent = !running || !p ? "" :
    `${p.label}: ${percent.toFixed(1)}%, ${human(p.done)} of ${human(p.total)}${timeLeft(p)}`;
  const state = byId("job-state");
  const text = running ? (p ? "" : "Working...") :
    { done: job.message || "Finished.", stopped: "Stopped. Finished parts are kept.", failed: job.message }[job.state];
  if (state.textContent !== text) state.textContent = text;
  state.className = job.state === "failed" ? "bad" : "";
  byId("job-details").hidden = job.log.length === 0;
  byId("job-log").textContent = job.log.join("\n");
}

async function followJob() {
  clearTimeout(timer);
  const before = job && job.state;
  try {
    job = (await api("/api/job")).job;
    showJob();
  } catch (e) {
    if (before === "running") {
      byId("job-state").textContent = e.message;
      byId("job-numbers").textContent = "";
    }
  }
  if (before === "running" && job.state !== "running") render(false);
  if (job && job.state === "running") timer = setTimeout(followJob, 1000);
  for (const b of document.querySelectorAll("[data-starts]")) {
    b.disabled = b.dataset.off === "1" || Boolean(job && job.state === "running");
  }
}

async function start(body, errorBox) {
  errorBox.replaceChildren();
  try {
    await api("/api/jobs", body);
    dismissed = false;
    await followJob();
    byId("job").scrollIntoView({ block: "start" });
  } catch (e) {
    errorBox.replaceChildren(h("p", { class: "bad" }, e.message));
  }
}

function starter(text, body, errorBox, main) {
  return h("button", { type: "button", class: main && "main", "data-starts": "1",
    disabled: Boolean(job && job.state === "running"),
    onclick: () => start(typeof body === "function" ? body() : body, errorBox) }, text);
}

byId("job-stop").addEventListener("click", async (e) => {
  e.target.disabled = true;
  byId("job-state").textContent = "Stopping...";
  try {
    await api("/api/job/stop", {});
  } catch (problem) {
    byId("job-state").textContent = problem.message;
  }
  e.target.disabled = false;
  followJob();
});

byId("job-close").addEventListener("click", () => {
  dismissed = true;
  showJob();
  view.focus();
});

// ---------------------------------------------------------------- pages

function linkForm() {
  const input = h("input", { type: "text", id: "link", name: "link", autocomplete: "off", spellcheck: "false",
    placeholder: "https://huggingface.co/owner/model-name", required: true });
  return h("form", { class: "row", onsubmit: (e) => {
    e.preventDefault();
    location.hash = addLink(input.value.trim());
  } },
  h("div", { class: "field wide" }, h("label", { for: "link" }, "Hugging Face link"), input),
  h("button", { class: "main", type: "submit" }, "Show versions"));
}

async function vaultPage() {
  const v = await api("/api/vault");
  const saved = new Set(v.models.map((m) => m.repo));
  const wanted = Object.keys(v.marks).filter((repo) => !saved.has(repo));
  return [
    h("h1", {}, "Your vault"),
    v.connected ? linkForm() : h("div", { class: "note problem" },
      h("p", {}, "Telegram isn't connected yet. Run this in your terminal, then reload this page:"),
      h("p", {}, h("code", {}, "python modelvault.py setup"))),
    v.models.length === 0
      ? h("p", { class: "muted" }, "Nothing is archived yet. Paste a link above to choose what to save.")
      : h("ul", { class: "models" }, v.models.slice().reverse().map((m) => h("li", {},
        h("h2", {}, h("a", { href: modelLink(m.id) }, m.repo)), strip(m), facts(m)))),
    wanted.length > 0 && h("section", {}, h("h2", {}, "Marked important, not archived"),
      h("ul", { class: "models" }, wanted.map((repo) => h("li", {}, h("a", { href: addLink(repo) }, repo))))),
  ];
}

async function addPage(query) {
  const info = await api(`/api/inspect?link=${encodeURIComponent(query.get("link") || "")}`);
  const errors = h("div", { role: "alert" });
  const boxes = info.choices.map((c, i) => h("input", { type: "checkbox", id: `pick-${i}`, checked: c.suggested, onchange: update }));
  const total = h("p");
  const button = starter("", () => ({ action: "archive", repo: info.repo, commit: info.commit,
    picks: info.choices.filter((_, i) => boxes[i].checked).map((c) => c.name) }), errors, true);

  function update() {
    const picked = info.choices.filter((_, i) => boxes[i].checked);
    const size = info.small.size + picked.reduce((a, c) => a + c.size, 0);
    const none = info.choices.length > 0 && picked.length === 0;
    button.dataset.off = none ? "1" : "";
    button.disabled = none || Boolean(job && job.state === "running");
    button.textContent = `Archive ${human(size)}`;
    total.textContent = none ? "Choose at least one version."
      : `This uses about ${human(2 * size)} of internet data: once down from Hugging Face, once up to Telegram. Nothing is saved on this computer.`;
  }
  update();
  return [
    h("h1", {}, info.repo),
    h("p", { class: "facts" }, h("span", {}, `Licence: ${info.license || "not stated"}`),
      h("span", { class: "hash" }, info.commit.slice(0, 12)),
      info.gated && h("span", { class: "warn" }, "Gated: accept its terms on Hugging Face first")),
    h("section", {}, h("h2", {}, "Versions"),
      info.choices.length === 0 ? h("p", {}, "This model only has small files.")
        : h("ul", { class: "choices" }, info.choices.map((c, i) => h("li", {}, h("label", { for: `pick-${i}` }, boxes[i],
          h("span", { class: "what" }, c.name, c.count > 1 && h("span", { class: "muted" }, ` (${c.count} files)`),
            c.suggested && h("span", { class: "good" }, " Suggested")),
          h("span", { class: "size" }, human(c.size)))))),
      h("p", { class: "muted" }, `Always included: ${count(info.small.count, "small file", "small files")}, ${human(info.small.size)}.`)),
    h("div", { class: "next" }, button, total), errors, cardSection(info.repo),
  ];
}

function cardSection(repo) {
  const body = h("div");
  const button = h("button", { type: "button", onclick: async () => {
    button.disabled = true;
    body.replaceChildren(h("p", {}, "Reading the model card..."));
    try {
      const card = await api(`/api/card?repo=${encodeURIComponent(repo)}`);
      body.replaceChildren(card.text === null
        ? h("p", {}, "There is no model card to read. It may be missing, or the repo may be gone or gated.")
        : h("pre", { tabindex: "0" }, card.text));
      button.hidden = card.text !== null;
    } catch (e) {
      body.replaceChildren(h("p", { class: "bad" }, e.message));
    }
    button.disabled = false;
  } }, "Read the model card");
  return h("section", {}, h("h2", {}, "Model card on Hugging Face"), button, body);
}

function nextStep(m, errors) {
  const [text, body, why] = {
    incomplete: ["Continue archiving", { action: "continue", id: m.id }, "Finished parts are kept, so this carries on from there."],
    damaged: ["Repair", { action: "repair", id: m.id }, "Finds the bad parts and uploads only those again."],
    stored: ["Verify", { action: "verify", id: m.id }, `Downloads all ${human(m.size)} again and checks every file against its original hash.`],
    verified: ["Verify again", { action: "verify", id: m.id }, `Last verified ${m.verified_at ? when(m.verified_at) : ""}. Verifying downloads all ${human(m.size)}.`],
  }[m.status];
  return h("div", { class: "next" }, starter(text, body, errors, m.status !== "verified"), h("p", {}, why));
}

let lastFolder = "";     // kept when the page redraws after a command

function restoreSection(m, errors) {
  const folder = h("input", { type: "text", id: "folder", autocomplete: "off", spellcheck: "false", placeholder: "E:\\restored",
    value: lastFolder, oninput: () => { lastFolder = folder.value; } });
  const replace = h("input", { type: "checkbox", id: "replace" });
  const body = (action) => () => ({ action, id: m.id, folder: folder.value, replace: replace.checked });
  return h("section", {}, h("h2", {}, "Restore"),
    h("p", {}, `Writes ${human(m.size)} to a folder and checks every file. If Telegram can't supply a part, another copy is used.`),
    h("div", { class: "row" }, h("div", { class: "field wide" }, h("label", { for: "folder" }, "Folder"), folder)),
    h("label", { class: "tick", for: "replace" }, replace, "Replace files there that differ from the archive"),
    h("div", { class: "actions" }, starter("Restore to this folder", body("restore"), errors, m.status === "verified"),
      starter("Make it a second copy", body("export"), errors)),
    h("p", { class: "muted" }, "A second copy, such as one on an external drive, is read back to check the drive and remembered for later restores and repairs."));
}

async function modelPage(query) {
  const m = await api(`/api/model?id=${encodeURIComponent(query.get("id") || "")}`);
  const errors = h("div", { role: "alert" });
  const mark = h("button", { type: "button", onclick: async () => {
    try {
      await api("/api/mark", { repo: m.repo, important: !m.important });
      render(false);
    } catch (e) {
      errors.replaceChildren(h("p", { class: "bad" }, e.message));
    }
  } }, m.important ? "Remove the important mark" : "Mark as important");
  return [
    h("h1", {}, m.repo), facts(m), strip(m, true), nextStep(m, errors), errors,
    m.status !== "incomplete" && restoreSection(m, errors),
    m.status !== "incomplete" && h("section", {}, h("h2", {}, "Second copies"),
      m.copies.length === 0 ? h("p", {}, "None yet. To make one on a drive, use the restore section above.")
        : h("ul", { class: "timeline" }, m.copies.map((c) => h("li", {},
          h("span", { class: c.status === "damaged" ? "bad" : "" }, c.kind === "drive" ? `Drive, ${c.status}` : `Hugging Face, ${c.status}`),
          h("span", {}, c.location)))),
      m.copies.length > 0 && h("div", { class: "actions" }, starter("Check second copies", { action: "copies", id: m.id }, errors)),
      h("p", { class: "muted" }, "A private Hugging Face copy needs your login there, so it is made in the terminal: ",
        h("code", {}, `python modelvault.py mirror ${m.id}`))),
    h("section", {}, h("h2", {}, "History"),
      h("ol", { class: "timeline" }, m.timeline.map((e) => h("li", {}, h("time", { datetime: e.at }, when(e.at)),
        h("span", {}, e.word, e.detail && `: ${e.detail}`, e.checks > 1 && ` (${e.checks} checks, last ${when(e.until)})`)))),
      h("div", { class: "actions" }, m.status !== "incomplete" && starter("Check the original", { action: "check", id: m.id }, errors), mark)),
    h("section", {}, h("h2", {}, "Files"),
      h("ul", { class: "files" }, m.files.map((f) => h("li", {}, h("span", {}, f.path), h("span", {}, human(f.size)),
        h("span", { class: "muted" }, f.parts === f.needed ? count(f.parts, "part", "parts") : `${f.parts} of ${f.needed} parts`)))),
      h("p", { class: "muted" }, `Licence: ${m.license || "not stated"}. Version `, h("span", { class: "hash" }, m.commit), ".")),
    cardSection(m.repo),
  ];
}

function select(id, label, options, value) {
  const box = h("select", { id, name: id }, options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
  return h("div", { class: "field" }, h("label", { for: id }, label), box);
}

function searchForm(query) {
  return h("form", { class: "row", onsubmit: (e) => {
    e.preventDefault();
    const wanted = `#/find?${new URLSearchParams(new FormData(e.target))}`;
    if (location.hash === wanted) render(true);
    else location.hash = wanted;
  } },
  h("div", { class: "field wide" }, h("label", { for: "words" }, "Words in the name"),
    h("input", { type: "search", id: "words", name: "words", value: query.get("words") || "", placeholder: "qwen, llama, 8b" })),
  select("label", "Label", [["", "Any"], ["documented", "Documented"], ["claimed", "Claimed"], ["unclear", "Unclear"]], query.get("label") || ""),
  select("sort", "Order", [["downloads", "Most downloaded"], ["updated", "Recently updated"], ["likes", "Most liked"]], query.get("sort") || "downloads"),
  h("button", { class: "main", type: "submit" }, "Search"));
}

function found(r) {
  const errors = h("div", { role: "alert" });
  const mark = h("button", { type: "button", onclick: async () => {
    try {
      await api("/api/mark", { repo: r.repo, important: !r.important });
      r.important = !r.important;
      mark.textContent = r.important ? "Remove the important mark" : "Mark as important";
    } catch (e) {
      errors.replaceChildren(h("p", { class: "bad" }, e.message));
    }
  } }, r.important ? "Remove the important mark" : "Mark as important");
  const label = { documented: "Documented", claimed: "Claimed", unclear: "Unclear" }[r.label];
  return h("li", {},
    h("h2", {}, h("a", { href: addLink(r.repo) }, r.repo)),
    h("p", {}, h("strong", {}, `${label}: `), r.evidence.join("; ")),
    h("p", { class: "facts muted" },
      h("span", {}, r.size === null ? "Size unknown" : `${human(r.suggested)} suggested, ${human(r.size)} for everything`),
      h("span", {}, r.formats.join(", ")), h("span", {}, `Licence: ${r.license || "not stated"}`),
      h("span", {}, `Updated ${r.updated || "unknown"}`), r.gated && h("span", {}, "Gated")),
    r.base.length > 0 && h("p", { class: "muted" }, `Based on ${r.base.slice(0, 3).join(", ")}`),
    h("div", { class: "actions" }, r.saved ? h("a", { href: modelLink(r.saved) }, "In your vault") : null, mark), errors);
}

async function findPage(query, draw) {
  const top = [h("h1", {}, "Find abliterated models"), searchForm(query)];
  if (!query.has("words")) {
    return [...top, h("p", { class: "muted" }, "Searches Hugging Face and reads each model card for evidence. No weights are downloaded. Leave the words empty to see the most downloaded.")];
  }
  draw([...top, h("p", { role: "status" }, "Searching Hugging Face and reading the model cards...")]);
  const { results } = await api(`/api/search?${query}`);
  return [...top,
    h("p", { class: "muted" }, "Labels describe what each repo says about itself. ModelVault hasn't tested the models."),
    results.length === 0 ? h("p", {}, "No abliterated models matched. Try fewer words, or set the label to Any.")
      : h("ul", { class: "models" }, results.map(found))];
}

// ---------------------------------------------------------------- moving between pages

const PAGES = { "/": ["vault", vaultPage, "Your vault"], "/find": ["find", findPage, "Find models"],
  "/add": ["vault", addPage, "Choose versions"], "/model": ["vault", modelPage, "Model"] };
let latest = 0;

async function render(moved) {
  const mine = ++latest;
  const [path, query] = location.hash.replace(/^#/, "").split("?");
  const [tab, page, title] = PAGES[path] || PAGES["/"];
  const draw = (nodes) => {
    if (mine === latest) view.replaceChildren(...nodes.filter(Boolean));
  };
  document.title = `${title} - ModelVault`;
  for (const a of document.querySelectorAll("nav a")) {
    if (a.dataset.page === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  if (moved) draw([h("p", { role: "status" }, path === "/add" ? "Asking Hugging Face for the file list..." : "Loading...")]);
  try {
    draw(await page(new URLSearchParams(query || ""), draw));
  } catch (e) {
    if (!(e instanceof Problem)) throw e;
    draw([h("h1", {}, title), h("div", { class: "note problem", role: "alert" }, h("p", {}, e.message)),
      path === "/add" ? linkForm() : h("button", { type: "button", onclick: () => render(true) }, "Try again")]);
  }
  if (moved && mine === latest) {
    window.scrollTo(0, 0);
    view.focus({ preventScroll: true });
  }
}

byId("skip").addEventListener("click", (e) => {
  e.preventDefault();
  view.focus();
});

window.addEventListener("hashchange", () => {
  if (location.hash.startsWith("#token=")) {
    token = takeToken();
    followJob();
  }
  render(true);
});

followJob().then(() => render(false));

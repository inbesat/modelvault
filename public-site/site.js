"use strict";

// Everything from the list is added as text, never as HTML.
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
const HUB = "https://huggingface.co";
const count = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });
const onWindows = /win/i.test(navigator.userAgentData ? navigator.userAgentData.platform : navigator.platform);

let config = null;
let models = null;
let words = "";

async function load() {
  if (models) return;
  config = await (await fetch("/config.json")).json();
  byId("name").textContent = config.name;
  const repo = String(config.list).match(/^https:\/\/raw\.githubusercontent\.com\/([\w-]+\/[\w.-]+)\//);
  if (repo) {
    byId("contact-link").href = `https://github.com/${repo[1]}/issues/new`;
    byId("contact").hidden = false;
  }
  const reply = await fetch(config.list, { cache: "no-cache" });
  if (reply.status === 404) models = [];          // nothing was published yet
  else if (!reply.ok) throw new Error(`The list answered with ${reply.status}.`);
  else models = readList(await reply.json());
}

// What people look for first: the model files, not its small settings files.
const bySize = (files) => files.slice().sort((a, b) => b.size - a.size);

function row(m, level = "h2") {
  const files = bySize(m.files);
  return h("li", {}, pattern(files[0].sha256), h("span", { class: "weight" }, human(m.size)),
    h("div", {}, h(level, {}, h("a", { href: `#/model/${m.id}` }, m.repo)),
      h("p", { class: "facts" }, h("span", {}, files[0].path), files.length > 1 && h("span", {}, `and ${count(files.length - 1, "more file", "more files")}`),
        h("span", {}, `Licence: ${m.license}`), m.published && h("span", {}, `Added ${day(m.published)}`))));
}

function listPage() {
  const list = h("ul", { class: "models" });
  const status = h("p", { class: "muted", role: "status" });
  const box = h("input", { type: "search", id: "words", autocomplete: "off", spellcheck: "false", value: words, oninput: () => draw() });
  function draw() {
    words = box.value.trim();
    const found = models.filter((m) => matches(m, words));
    list.replaceChildren(...found.map((m) => row(m)));
    list.hidden = found.length === 0;
    status.textContent = found.length === 0 ? `No model here matches "${words}".` : count(found.length, "model", "models");
  }
  const intro = [h("h1", {}, "AI models you can download without an account"),
    h("p", {}, "Unchanged copies of openly licensed models from Hugging Face, with a checksum for every file.")];
  if (models.length === 0) return [...intro, h("p", { class: "filter" }, h("strong", {}, "No models have been published yet."), " They appear here once they are.")];
  draw();
  return [...intro, h("label", { class: "filter", for: "words" }, "Search by name, file or licence", box), status, list];
}

// Whether the original can still be reached, asked straight from the visitor's browser.
async function original(m, box) {
  try {
    const reply = await fetch(`${HUB}/api/models/${m.repo}`, { referrerPolicy: "no-referrer" });
    if (reply.ok) box.append(h("span", { class: "good" }, "Still online"));
    else if ([401, 404].includes(reply.status)) box.append(h("span", { class: "bad" }, "Gone or private"));
  } catch {
    // The link next to it still works, so there is nothing to report.
  }
}

const SMALL = 10_000_000;      // settings and readme files, which nobody comes here for

function fileRow(m, f, useCommand) {
  const from = m.sources[0];
  const single = f.parts.length === 1;
  return h("li", {}, h("div", { class: "file" }, pattern(f.sha256), h("div", {}, h("strong", {}, f.path),
    h("span", { class: "muted" }, human(f.size), f.parts.length > 1 && `, in ${f.parts.length} parts because of its size`))),
  single && h("a", { class: f.size > SMALL ? "button main" : "button", href: from + f.parts[0].name, "aria-label": `Download ${f.path}, ${human(f.size)}` }, "Download"),
  f.parts.length > 1 && h("button", { type: "button", class: "main", onclick: () => useCommand(f), "aria-label": `Download ${f.path} with a command` },
    "Download with a command"),
  f.parts.length > 1 && h("div", { class: "parts" }, h("span", { class: "muted" }, "Or the parts, to join yourself:"), f.parts.map((p, i) =>
    h("a", { href: from + p.name, "aria-label": `Download part ${i + 1} of ${f.path}` }, `Part ${i + 1}, ${human(p.size)}`))),
  h("p", { class: "hash" }, `SHA-256 ${f.sha256}`));
}

/** The section, and a function that chooses one file in it. */
function commandSection(m) {
  const files = bySize(m.files);
  const option = (value, text, selected) => h("option", { value, selected }, text);
  const what = h("select", { id: "what", onchange: draw }, option("all", `All files, ${human(m.size)}`),
    files.length > 1 && files.map((f, i) => option(String(i), `${f.path}, ${human(f.size)}`)));
  const system = h("select", { id: "system", onchange: draw }, option("windows", "Windows", onWindows), option("unix", "macOS or Linux", !onWindows));
  const code = h("pre", { tabindex: "0", "aria-label": "Command" });
  const where = h("li");
  const space = h("p", { class: "muted" });
  const said = h("span", { role: "status" });
  function draw() {
    const chosen = what.value === "all" ? m.files : [files[Number(what.value)]];
    const windows = system.value === "windows";
    code.textContent = (windows ? windowsCommand : unixCommand)(m, chosen);
    where.textContent = windows ? "Open the Start menu, type PowerShell and open it." : "Open the Terminal.";
    const joining = Math.max(...chosen.map((f) => f.size));
    space.textContent = `Files are saved in Downloads/${folderName(m)}. It needs ${human(chosen.reduce((a, f) => a + f.size, 0) + joining)} of free space while it works.`;
    said.textContent = "";
  }
  draw();
  const copy = h("button", { type: "button", onclick: async () => {
    try {
      await navigator.clipboard.writeText(code.textContent);
      said.textContent = "Copied";
    } catch {
      getSelection().selectAllChildren(code);
      said.textContent = "Selected. Press Ctrl+C to copy.";
    }
  } }, "Copy the command");
  const title = h("h2", { tabindex: "-1" }, "Download and check with one command");
  const section = h("section", {}, title,
    h("p", {}, "It downloads the files, joins the ones that come in parts and checks each against its checksum. If it stops, run it again and it continues."),
    h("div", { class: "choose" }, h("label", { for: "what" }, "Files", what), h("label", { for: "system" }, "Your system", system)),
    h("ol", { class: "steps" }, where, h("li", {}, "Copy the command, paste it there and press Enter.")),
    h("div", { class: "act" }, copy, said), code, space);
  return [section, (f) => {
    if (files.length > 1) what.value = String(files.indexOf(f));
    draw();
    title.scrollIntoView();
    title.focus({ preventScroll: true });
  }];
}

function modelPage(id) {
  const m = models.find((x) => x.id === id);
  if (!m) return [h("h1", {}, "This model isn't here"), h("p", {}, "It may have been taken down, or the link is incomplete."), h("p", {}, h("a", { href: "#/models" }, "See all models"))];
  const source = h("dd", { class: "facts" }, h("a", { href: `${HUB}/${m.repo}`, rel: "noopener noreferrer" }, "Hugging Face"));
  original(m, source);
  const [command, useCommand] = commandSection(m);
  const fact = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value));
  return [h("a", { class: "back", href: "#/models" }, "All models"), h("h1", { class: "model" }, m.repo),
    h("dl", { class: "slip" }, h("div", {}, h("dt", {}, "Size"), h("dd", { class: "weight" }, human(m.size))), fact("Licence", m.license),
      m.published && fact("Added", day(m.published)), fact("Version", m.commit.slice(0, 12)), h("div", {}, h("dt", {}, "Original"), source)),
    h("section", {}, h("h2", {}, count(m.files.length, "file", "files")), h("ul", { class: "files" }, bySize(m.files).map((f) => fileRow(m, f, useCommand)))),
    command];
}

let latest = 0;

async function render(moved) {
  const mine = ++latest;
  if (!models) view.replaceChildren(h("p", { role: "status" }, "Loading the list of models..."));
  let nodes;
  let home = false;
  try {
    await load();
    const model = location.hash.match(/^#\/model\/([\w-]+)$/);
    if (mine !== latest) return;
    leaveHome();
    home = !model && location.hash !== "#/models";
    nodes = model ? modelPage(model[1]) : home ? homePage() : listPage();
  } catch (e) {
    nodes = [h("h1", {}, "The list of models didn't load"), h("p", {}, e instanceof TypeError ? "Check your internet connection." : e.message),
      h("button", { type: "button", onclick: () => render(false) }, "Try again")];
  }
  if (mine !== latest) return;
  view.classList.toggle("wide", !home);
  if (home) byId("to-models").removeAttribute("aria-current");
  else byId("to-models").setAttribute("aria-current", "page");
  view.replaceChildren(...nodes);
  const title = view.querySelector("h1").textContent;
  document.title = config && !home ? `${title} - ${config.name}` : config ? config.name : document.title;
  if (moved) {
    window.scrollTo(0, 0);
    view.focus({ preventScroll: true });
  }
}

byId("skip").addEventListener("click", (e) => {
  e.preventDefault();
  view.focus();
});
window.addEventListener("hashchange", () => render(true));
render(false);

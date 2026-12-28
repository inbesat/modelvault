"use strict";

// Transfers, Health and This PC, and the parts of a model's page about checks and versions.
// app.js loads after this and has the shared pieces, such as h, api and starter.

// Opens ModelVault's own page on the PC, for what the website isn't allowed to do.
function openPageButton(text = "Open ModelVault on this PC") {
  const status = h("p", { role: "status" });
  return h("div", { class: "next" }, h("button", { type: "button", onclick: async () => {
    try {
      await api("/api/open-page", {});
      status.textContent = "It is opening in your browser.";
    } catch (e) {
      status.textContent = e.message;
    }
  } }, text), status);
}

// ---------------------------------------------------------------- transfers

const TRANSFER = {
  queued: ["Waiting", ""], running: ["Running now", "good"], done: ["Finished", "good"], failed: ["Failed", "bad"],
  cancelled: ["Stopped", ""], interrupted: ["Cut off", "warn"], skipped: ["Skipped", "warn"],
};
const PC_ONLY = ["repair", "export", "import", "kit", "mirror", "copies"];

function mayRetry(j) {
  if (!["failed", "cancelled", "interrupted"].includes(j.state)) return false;
  if (j.after_job && !j.started_at) return false;      // it never learned which model it was for
  return !(SITE && PC_ONLY.includes(j.action));
}

function transferTime(j) {
  if (j.state === "queued") return `Added ${when(j.created_at)}`;
  if (j.state === "running") return `Started ${when(j.started_at)}`;
  return j.finished_at ? when(j.finished_at) : "";
}

function transferRow(j, act, position) {
  const bar = h("div");
  const numbersLine = h("p", { class: "numbers" });
  const track = h("div", { class: "bar", role: "progressbar", "aria-label": j.title, "aria-valuemin": "0", "aria-valuemax": "100" }, bar);
  const printed = h("pre", { tabindex: "0" });
  const details = h("details", { ontoggle: async () => {
    if (!details.open) return;
    try {
      printed.textContent = (await api(`/api/queue/job?id=${j.id}`)).log.join("\n") || "Nothing yet.";
    } catch (e) {
      printed.textContent = e.message;
    }
  } }, h("summary", {}, "What the command printed"), printed);

  function progress(now) {
    const p = now.progress;
    const shown = now.state !== "done" && p?.total > 0;
    track.hidden = numbersLine.hidden = !shown;
    if (!shown) return;
    const percent = percentOf(p);
    bar.style.width = `${percent}%`;
    track.setAttribute("aria-valuenow", percent.toFixed(0));
    numbersLine.textContent = now.state === "running" ? numbers(p) : lastProgressText(p);
  }
  progress(j);
  const label = (text) => ({ "aria-label": `${text}: ${j.title}` });
  const upload = ["archive", "continue"].includes(j.action);
  const retry = retryButtonLabel(j.action, j.state);
  const canMove = can("queue-controls") && position > 1 && !j.after_job &&
    !(SITE && [...PC_ONLY, "restore", "publish", "unpublish", "group"].includes(j.action));
  const node = h("li", { class: "transfer" },
    h("h3", {}, j.model_id ? h("a", { href: modelLink(j.model_id) }, j.title) : j.title),
    h("p", { class: "facts" }, word(j.stopping ? ["Stopping...", "warn"] : TRANSFER[j.state]), h("span", { class: "muted" }, transferTime(j)),
      j.origin === "page" && SITE && h("span", { class: "muted" }, "Started on this PC")),
    position && h("p", { class: "muted" }, j.after_job ? "Waiting for the previous transfer to finish" : `Queue position ${position}`),
    numbersLine, track, j.message && h("p", { class: j.state === "failed" ? "bad" : "" }, withInvite(j.message)),
    h("div", { class: "actions" },
      canMove && h("button", { type: "button", ...label("Run next"), onclick: () => act("next", j.id) }, "Run next"),
      j.state === "running" && !j.stopping && upload && j.model_id && can("queue-controls") &&
        h("button", { type: "button", ...label("Pause upload"), onclick: () => act("pause-upload", j.id) }, "Pause upload"),
      j.state === "queued" && h("button", { type: "button", ...label("Cancel"), onclick: () => act("cancel", j.id) }, "Cancel"),
      j.state === "running" && !j.stopping && h("button", { type: "button", ...label("Stop"), onclick: () => act("cancel", j.id) }, "Stop"),
      mayRetry(j) && h("button", { type: "button", ...label(retry), onclick: () => act("retry", j.id) }, retry)),
    j.state !== "queued" && details);
  return { node, progress };
}

async function transfersPage() {
  const problem = h("div", { role: "alert" });
  const hold = h("div");
  const summary = h("p", { class: "muted", role: "status" });
  const stale = h("p", { class: "warn", role: "status", hidden: true });
  const notice = h("p", { role: "status", hidden: true });
  let previousActive = null;
  const pageId = latest;
  let pending = false, refresh = 0;
  const now = h("ul", { class: "transfers" });
  const over = h("ul", { class: "transfers" });
  const nothing = h("p", {}, "Nothing is running or waiting. Store a model from ", h("a", { href: "#/find" }, "Find models"), " and it shows up here.");
  const past = h("section", {}, h("h2", {}, "Earlier"), over);
  const pauseButton = h("button", { type: "button", onclick: () => act("pause") }, "Pause after this one");
  const rows = new Map();      // rows that didn't change stay, so an opened one doesn't close every second

  async function act(what, id) {
    if (pending) return;
    pending = true;
    problem.replaceChildren(...(what === "retry" && SITE ? [h("p", {}, "If this needs your yes, ModelVault is asking on this PC.")] : []));
    try {
      await api(`/api/queue/${what}`, id === undefined ? {} : { id });
      problem.replaceChildren();
    } catch (e) {
      if (e instanceof NotConnected) return lost(e);
      problem.replaceChildren(h("p", { class: "bad" }, e.message));
    } finally {
      pending = false;
    }
    followJob();
  }

  function place(list, jobs) {
    let waiting = 0;
    const nodes = jobs.map((j) => {
      const position = j.state === "queued" ? ++waiting : null;
      const looks = JSON.stringify([j.state, j.message, j.stopping, j.model_id, position]);
      let row = rows.get(j.id);
      if (!row || row.looks !== looks) {
        row = { ...transferRow(j, act, position), looks };
        rows.set(j.id, row);
      }
      row.progress(j);
      return row.node;
    });
    if (nodes.length !== list.children.length || nodes.some((n, i) => n !== list.children[i])) list.replaceChildren(...nodes);
    list.hidden = nodes.length === 0;
  }

  async function fill() {
    const request = ++refresh;
    const q = await api("/api/queue", undefined, 10000);
    if (request !== refresh || pageId !== latest) return;
    stale.hidden = true;
    const ids = new Set(q.jobs.map(j => j.id));
    for (const id of rows.keys()) if (!ids.has(id)) rows.delete(id);
    const open = q.jobs.filter((j) => ["queued", "running"].includes(j.state));
    const waiting = open.filter((j) => j.state === "queued").length;
    const active = open.find(j => j.state === "running");
    if (previousActive && previousActive !== active?.id) {
      const finished = q.jobs.find(j => j.id === previousActive);
      notice.hidden = !finished || !["failed", "done", "interrupted"].includes(finished.state);
      if (!notice.hidden) {
        notice.className = finished.state === "done" ? "note" : "note problem";
        notice.textContent = `${finished.title} · ${finished.message || TRANSFER[finished.state][0]}`;
      }
    }
    previousActive = active?.id;
    const failed = q.jobs.filter(j => j.state === "failed").length;
    const text = [active ? "1 running" : "None running", `${waiting} waiting`, failed && `${failed} failed in recent history`].filter(Boolean).join(" · ");
    if (summary.textContent !== text) summary.textContent = text;
    const percent = active?.progress ? `${Math.floor(percentOf(active.progress))}% · ` : "";
    document.title = `${percent}Transfers - ModelVault`;
    place(now, open);
    place(over, q.jobs.filter((j) => !open.includes(j)));
    nothing.hidden = open.length > 0;
    past.hidden = over.children.length === 0;
    pauseButton.hidden = Boolean(q.hold) || !waiting;
    if (hold.dataset.text === (q.hold || "")) return;
    hold.dataset.text = q.hold || "";
    hold.replaceChildren(...(q.hold ? [h("div", { class: "note" }, h("p", {}, h("strong", {}, "Transfers are on hold.")), h("p", {}, q.hold),
      h("div", { class: "actions" }, h("button", { type: "button", class: "main", onclick: () => act("resume") }, "Carry on")))] : []));
  }
  await fill();
  if (latest !== pageId) return [];
  onTick = () => fill().catch((e) => {
    stale.textContent = `Showing the last update. ${e.message} Retrying…`;
    stale.hidden = false;
  });
  clearTimeout(timer);
  timer = setTimeout(followJob, 1000);
  return [h("div", { class: "head" }, h("div", {}, h("h1", {}, "Transfers"),
    summary), pauseButton),
  h("p", { class: "muted" }, can("queue-controls")
    ? "One transfer runs at a time. Pausing an upload holds the queue and keeps completed parts. The current part restarts when you resume."
    : "One transfer runs at a time. The others wait here."),
  problem, stale, hold, notice, now, nothing, past];
}

// ---------------------------------------------------------------- health

const UPSTREAM = {
  available: ["Still online", ""], changed: ["Online, with changes since you stored it", "warn"], gated: ["Online, but asks to accept its terms", "warn"],
  missing_or_private: ["Gone or private", "warn"], disabled: ["Disabled by Hugging Face", "warn"],
  rate_limited: ["Hugging Face asked for a break", ""], network_error: ["Couldn't be reached", ""], unknown: ["Not looked up yet", ""],
};
const PART_PROBLEM = { missing: "missing", wrong_size: "wrong size", changed: "wrong contents" };
const dayOf = (iso) => new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });

function originalLine(o) {
  const since = o.times > 1 && ["missing_or_private", "disabled"].includes(o.state) ? ` since ${dayOf(o.since)}` : "";
  return [word([UPSTREAM[o.state][0] + since, UPSTREAM[o.state][1]]), o.at && h("span", { class: "muted" }, ` Looked up ${dayOf(o.at)}`),
    o.failed && h("span", { class: "muted" }, `. The last try, ${dayOf(o.failed.at)}, got no clear answer`)];
}

// The one thing that helps most, for the worst reason a model has.
function remedy(r, errors) {
  const codes = r.reasons.map((x) => x.code);
  const has = (...wanted) => wanted.some((c) => codes.includes(c));
  if (has("damaged", "unfinished_repair")) return SITE ? null : starter("Repair", { action: "repair", id: r.id }, errors);
  if (has("unfinished")) return starter("Continue storing", { action: "continue", id: r.id }, errors);
  if (has("never_verified", "old_check")) return starter("Verify", { action: "verify", id: r.id }, errors);
  if (has("never_looked_up")) return starter("Look up the original", { action: "check", id: r.id }, errors);
  return null;
}

function healthRow(r, errors) {
  const button = remedy(r, errors);
  if (button) button.setAttribute("aria-label", `${button.textContent}: ${r.repo}`);
  return h("li", { class: "check" },
    h("div", {}, h("h3", {}, h("a", { href: modelLink(r.id) }, r.repo)), r.reasons.map((x) =>
      h("p", { class: { bad: "bad", warn: "warn" }[x.level] || "muted" }, x.text))),
    button);
}

async function healthPage() {
  const [{ models: all, counts }, { jobs }] = await Promise.all([api("/api/health"), api("/api/queue")]);
  // A model that is on its way isn't a problem.
  const moving = new Set(jobs.filter((j) => ["queued", "running"].includes(j.state) && ["archive", "continue"].includes(j.action)).map((j) => j.repo));
  const models = all.filter((r) => !(r.status === "incomplete" && moving.has(r.repo)));
  if (models.length === 0) return [h("h1", {}, "Health"), h("p", {}, "There is nothing to check yet. Store a model first.")];
  const errors = h("div", { role: "alert" });
  const at = (...levels) => models.filter((r) => levels.includes(r.level));
  const [bad, risky, fine] = [at("bad"), at("warn"), at("note", "good")];
  const group = (title, rows) => rows.length > 0 && h("section", {}, h("h2", {}, title), h("ul", { class: "checks" }, rows.map((r) => healthRow(r, errors))));
  const check = (text, action, why) => h("li", {}, starter(text, { action }, errors), h("p", {}, why));
  const fact = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value));
  return [h("h1", {}, "Health"),
    h("p", {}, bad.length + risky.length === 0 ? `Nothing needs attention in ${count(models.length, "archive", "archives")}.`
      : `${bad.length + risky.length} of ${count(models.length, "archive", "archives")} ${bad.length + risky.length === 1 ? "needs" : "need"} attention.`),
    h("dl", { class: "about" }, fact("Checked in full", `${counts.verified} of ${counts.all}`), fact("With a second copy", `${counts.second_copy} of ${counts.all}`),
      fact("Originals gone", String(counts.gone)), counts.unfinished > 0 && fact("Unfinished or on the way", String(counts.unfinished))),
    errors, bad.length > 0 && SITE && h("div", { class: "note" }, h("p", {}, "Repairing uploads parts again, so it is done in ModelVault on this PC."), openPageButton()),
    group("Needs help", bad), group("At risk", risky),
    h("section", {}, h("h2", {}, "Check all of them"), h("ul", { class: "jobs" },
      check("Quick scan", "scan", "Asks Telegram whether every part is still there with the right size. Downloads nothing."),
      check("Look up the originals", "check", "Asks Hugging Face whether each model is still online and unchanged."),
      check("Fill in missing details", "enrich", "Saves the model card, parameters and similar facts for models that don't have them yet."))),
    group("Fine", fine)];
}

// The same, for one model.
function healthSection(m) {
  const box = h("div", {}, h("p", { class: "muted", role: "status" }, "Loading..."));
  const errors = h("div", { role: "alert" });
  const fact = (name, ...value) => h("div", {}, h("dt", {}, name), h("dd", {}, ...value));
  (async () => {
    try {
      const r = (await api("/api/health")).models.find((x) => x.id === m.id);
      if (!r) return;
      box.replaceChildren(...[h("dl", { class: "about" },
        fact("Last full check", r.last_verified ? dayOf(r.last_verified) : "Never"),
        fact("Last quick scan", !r.last_scan ? "Never" : `${dayOf(r.last_scan.at)}, ${r.last_scan.problems === 0
          ? `all ${count(r.last_scan.parts, "part", "parts")} there` : `${r.last_scan.problems} of ${r.last_scan.parts} parts bad`}`),
        h("div", { class: "wide" }, h("dt", {}, "Original on Hugging Face"), h("dd", {}, ...originalLine(r.original).filter(Boolean)))),
      r.bad_parts.length > 0 && h("details", {}, h("summary", {}, count(r.bad_parts.length, "bad part", "bad parts")),
        h("ul", { class: "plain" }, r.bad_parts.map((b) => h("li", {}, `${b.path}, part ${b.idx + 1}: ${PART_PROBLEM[b.problem] || b.problem}, found ${dayOf(b.found_at)}`)))),
      ].filter(Boolean));
    } catch (e) {
      if (e instanceof NotConnected) lost();
      else box.replaceChildren(h("p", { class: "bad" }, e.message));
    }
  })();
  return h("section", {}, h("h2", {}, "Checks"), box, h("div", { class: "actions" },
    m.status !== "incomplete" && starter("Quick scan", { action: "scan", id: m.id }, errors),
    starter("Look up the original", { action: "check", id: m.id }, errors)), errors);
}

// ---------------------------------------------------------------- versions

function difference(d) {
  const files = (title, rows, line) => rows.length > 0 && [h("h4", {}, title), h("ul", { class: "plain" }, rows.map((f) => h("li", {}, line(f))))];
  const nothing = d.added.length + d.removed.length + d.changed.length + d.facts.length === 0 && !d.card_changed;
  return h("div", { class: "difference" },
    h("p", {}, nothing ? "They hold the same files." : `${count(d.same, "file is", "files are")} the same.`),
    files("Only in the newer one", d.added, (f) => `${f.path}, ${human(f.size)}`),
    files("Only in the older one", d.removed, (f) => `${f.path}, ${human(f.size)}`),
    files("Changed", d.changed, (f) => `${f.path}, ${human(f.was)} before and ${human(f.size)} after`),
    d.facts.length > 0 && [h("h4", {}, "Details"), h("ul", { class: "plain" }, d.facts.map((f) =>
      h("li", {}, `${f.name.replace(/^./, (c) => c.toUpperCase())}: ${f.was ?? "unknown"} before, ${f.now ?? "unknown"} after`)))],
    d.card_changed && h("p", {}, "The model card changed."));
}

// Only there when the vault holds more than one archive of the model.
function versionsSection(m) {
  const section = h("section", { hidden: true }, h("h2", {}, "Other archives of this model"));
  (async () => {
    const { versions } = await api("/api/versions?id=" + m.id).catch(() => ({ versions: [] }));
    if (versions.length < 2) return;
    const order = versions.map((v) => v.id);
    section.append(h("ul", { class: "versions" }, versions.filter((v) => v.id !== m.id).reverse().map((v) => {
      const box = h("div", { role: "status" });
      const pair = order.indexOf(v.id) < order.indexOf(m.id) ? [v.id, m.id] : [m.id, v.id];
      const what = (v.quantizations.length > 0 ? v.quantizations : v.formats).join(", ");
      return h("li", {}, h("h3", {}, h("a", { href: modelLink(v.id) }, `Stored ${dayOf(v.created)}`)),
        h("p", { class: "facts" }, word(STATUS[v.status]), h("span", {}, human(v.size)), what && h("span", {}, what),
          h("span", {}, v.commit === m.commit ? "Same version" : ["Version ", h("span", { class: "hash" }, v.commit.slice(0, 12))])),
        h("div", { class: "actions" }, h("button", { type: "button", "aria-label": `Compare with the archive stored ${dayOf(v.created)}`, onclick: async () => {
          try {
            box.replaceChildren(difference(await api(`/api/compare?from=${pair[0]}&to=${pair[1]}`)));
          } catch (e) {
            box.replaceChildren(h("p", { class: "bad" }, e.message));
          }
        } }, "Compare with this one")), box);
    })));
    section.hidden = false;
  })();
  return section;
}

// ---------------------------------------------------------------- this PC

function folderForm(id, label, button, action, errors) {
  const folder = h("input", { type: "text", id, autocomplete: "off", spellcheck: "false", placeholder: "E:\\backup" });
  return h("div", { class: "row" }, h("div", { class: "field wide" }, h("label", { for: id }, label), folder),
    starter(button, () => ({ action, folder: folder.value }), errors));
}

// The website's question appears on the PC. The local page asks it here.
function groupItem(ready, errors) {
  const question = "Make a private Telegram group called \"ModelVault storage\"?\n\nIt gets a topic for each category, and new models are stored there. Your channel stays as it is.";
  const button = h("button", { type: "button", "data-starts": "1", disabled: mustWait(),
    onclick: () => (SITE || ready || confirm(question)) && start({ action: "group" }, errors,
      SITE ? "ModelVault is asking you on this PC. Choose Yes there to continue." : "") },
  ready ? "New invite link" : "Create storage group");
  return h("li", {}, button, h("p", {}, ready
    ? "Your storage group is ready, and new models go to the topic of their category. This makes a link to open the group on your phone, and puts back any topic that is missing."
    : "Makes a private Telegram group with a topic for each category, like Chat, Coding and Vision. New models are stored there. Your channel stays as it is."));
}

async function pcPage() {
  const s = await api("/api/status");
  const errors = h("div", { role: "alert" });
  const fact = (name, value, kind) => h("div", {}, h("dt", {}, name), h("dd", { class: kind }, value));
  const ready = s.telegram.state === "ready";
  const answer = h("p", { role: "status" });
  const opens = (path, text) => h("button", { type: "button", onclick: async () => {
    try {
      await api(path, {});
      answer.textContent = "A page is opening in your browser.";
    } catch (e) {
      answer.textContent = e.message;
    }
  } }, text);
  return [h("h1", {}, "This PC"),
    h("dl", { class: "about" }, fact("ModelVault", s.version),
      fact("Telegram", { ready: "Set up", not_set_up: "Not set up", no_login: "Login missing", unreadable: "Settings can't be read" }[s.telegram.state], ready ? "good" : "bad"),
      fact("Last sync", s.last_sync ? when(s.last_sync) : "Never"),
      s.group && fact("Storage group", s.group.ready ? "Ready" : "Not made yet"),
      fact("Public downloads", s.publishing ? "Set up" : "Not set up")),
    !s.catalogue.ok && h("div", { class: "note problem" }, h("p", {}, s.catalogue.detail)),
    !ready && (["not_set_up", "no_login"].includes(s.telegram.state) ? telegramNote() : h("div", { class: "note problem" }, h("p", {}, s.telegram.detail))),
    errors,
    h("section", {}, h("h2", {}, "Connections"), h("ul", { class: "jobs" },
      h("li", {}, starter("Test the connections", { action: "doctor" }, errors), h("p", {}, "Tries Telegram, your channel and Hugging Face, and says what is wrong if one doesn't work.")),
      ready && h("li", {}, starter("Sync", { action: "sync" }, errors), h("p", {}, "Adds models that another PC stored with the same Telegram account.")),
      ready && can("storage-group") && groupItem(s.group?.ready, errors)),
    !SITE && h("div", { class: "actions" }, opens("/api/setup", "Change the Telegram setup"), opens("/api/github", s.publishing ? "Change public downloads" : "Set up public downloads")), answer),
    SITE ? h("section", {}, h("h2", {}, "More in ModelVault on this PC"),
      h("p", {}, "Repairing, second copies on a drive, restoring to a folder you choose and the recovery kit are kept off the website. They are on ModelVault's own page."), openPageButton())
      : h("section", {}, h("h2", {}, "Recovery kit"),
        h("p", {}, "A small folder with the list of every model and where its parts are, in case this PC is lost. It holds no models and no login. Keep it private, on another drive."),
        folderForm("kit-folder", "Folder to save it in", "Save a recovery kit", "kit", errors),
        h("p", {}, "To add the lists from a kit to this PC:"),
        folderForm("import-folder", "Folder of the kit", "Read a recovery kit", "import", errors))];
}

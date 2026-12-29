import {
  fetchCompare,
  fetchDetails,
  fetchHealth,
  fetchLocalModel,
  fetchPublishing,
  fetchSavedCard,
  fetchVersions,
  openGithubSetup,
  saveCategory,
} from "../api.js";
import {
  archiveStateBadge,
  badge,
  categoryLabel,
  categoryPicker,
  countLabel,
  dayDate,
  h,
  humanBytes,
  inferFormatFromFiles,
  kv,
  noticeBox,
  openConfirmDialog,
  partStrip,
  shortDate,
  shortHash,
  showToast,
} from "../components/ui.js";
import { setMark } from "../api.js";

const brief = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const whole = new Intl.NumberFormat("en");

function renderCategoryPanel(ctx, m) {
  const status = h("p", { class: "page-subtitle", role: "status" });
  let current = { category: m.category, uncensored: Boolean(m.uncensored) };
  const btn = h("button", { type: "button", class: "primary" }, "Save category");

  const picker = categoryPicker("model-category", m.category ? m : (m.suggested || {}), () => {
    const val = picker.value();
    btn.disabled = !val.category || (val.category === current.category && val.uncensored === current.uncensored);
    status.textContent = "";
  });

  const init = picker.value();
  btn.disabled = !init.category || (init.category === current.category && init.uncensored === current.uncensored);
  status.textContent = m.category ? "" : "Suggested automatically; save to store and share in storage group.";

  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      const val = picker.value();
      await saveCategory(m.id, val.category, val.uncensored);
      current = val;
      picker.clearDirty();
      status.textContent = "Saved.";
      ctx.refreshQueueNow();
      showToast(`Category saved: ${categoryLabel(val.category)}`);
      ctx.refresh();
    } catch (e) {
      status.textContent = e.message;
      btn.disabled = false;
    }
  });

  return h("div", { class: "panel" },
    h("div", { class: "section-head" },
      h("h2", {}, "Category & Topic Routing"),
      current.category && badge(categoryLabel(current.category), "cat")),
    ...picker.nodes,
    h("div", { class: "page-actions mt-2" }, btn),
    status,
    h("p", { class: "page-subtitle mt-2" }, "Existing files remain in their original Telegram storage topic when recategorized."));
}

function renderPublishPanel(ctx, m) {
  const body = h("div", {}, h("p", { class: "page-subtitle", role: "status" }, "Checking GitHub publishing status..."));
  const problem = h("div", { role: "alert" });

  function actionBtn(label, action, title, message, primary = false) {
    return h("button", {
      type: "button",
      class: primary ? "primary" : "",
      "data-starts": "1",
      onclick: () => openConfirmDialog({
        title,
        description: message,
        confirmLabel: label,
        danger: action === "unpublish",
        onConfirm: () => ctx.runJob({ action, id: m.id }, problem),
      }),
    }, label);
  }

  function setupBtn(text) {
    const status = h("p", { class: "page-subtitle", role: "status" });
    return h("div", {},
      h("button", {
        type: "button",
        onclick: async () => {
          try {
            await openGithubSetup();
            status.textContent = "GitHub publishing setup opened in your browser. Reload once configured.";
          } catch (e) {
            status.textContent = e.message;
          }
        },
      }, text),
      status);
  }

  fetchPublishing().then((pub) => {
    if (!body.isConnected) return;
    if (!pub.ready) {
      body.replaceChildren(
        h("p", { class: "page-subtitle mb-2" }, "Mirror verified models to a public GitHub release repo while keeping your Telegram channel private."),
        setupBtn("Set up GitHub publishing")
      );
      return;
    }
    if (pub.problem) {
      body.replaceChildren(
        h("p", { class: "page-subtitle text-bad mb-2" }, pub.problem),
        setupBtn("Update GitHub repo or key")
      );
      return;
    }
    if ((pub.public || []).includes(m.id)) {
      body.replaceChildren(
        h("div", { class: "badges mb-2" }, badge("Public on GitHub", "ok"), h("span", { class: "mono text-sm" }, pub.repo)),
        actionBtn(
          "Take down",
          "unpublish",
          `Take down ${m.repo} from GitHub?`,
          `Deletes public release assets for ${m.repo} from ${pub.repo}. Your private Telegram archive stays untouched.`
        )
      );
      return;
    }
    if (pub.blocked && pub.blocked[m.id]) {
      body.replaceChildren(h("p", { class: "page-subtitle" }, `Blocked from public release: ${pub.blocked[m.id]}`));
      return;
    }
    body.replaceChildren(
      h("p", { class: "page-subtitle mb-2" }, `Streams ${humanBytes(m.size)} from Telegram into ${pub.repo} and sets it public only after every checksum matches.`),
      actionBtn(
        "Make public on GitHub",
        "publish",
        `Publish ${m.repo} to ${pub.repo}?`,
        `Anyone will be able to download ${m.repo} (${humanBytes(m.size)}) from GitHub. Requires upload bandwidth and uses your configured GitHub repository.`,
        true
      )
    );
  }).catch((e) => {
    if (body.isConnected) body.replaceChildren(h("p", { class: "page-subtitle text-bad" }, e.message));
  });

  return h("div", { class: "panel" },
    h("div", { class: "section-head" },
      h("h2", {}, "Public Download (GitHub)"),
      badge("Explicit confirmation", "neutral")),
    body,
    ctx.busyNote(`Making ${m.repo} public`),
    problem);
}

function renderHealthCheckPanel(ctx, m) {
  const box = h("div", {}, h("p", { class: "page-subtitle", role: "status" }, "Checking health details..."));
  const errors = h("div", { role: "alert" });
  fetchHealth().then((health) => {
    if (!box.isConnected) return;
    const r = (health.models || []).find((x) => x.id === m.id);
    if (!r) {
      box.replaceChildren(h("p", { class: "page-subtitle" }, "No extended health diagnostics yet."));
      return;
    }
    box.replaceChildren(
      h("div", { class: "kv-grid" },
        kv("Last full verify", r.last_verified ? dayDate(r.last_verified) : "Never"),
        kv("Last quick scan", r.last_scan ? `${dayDate(r.last_scan.at)} · ${r.last_scan.problems === 0 ? `${r.last_scan.parts} parts OK` : `${r.last_scan.problems} of ${r.last_scan.parts} bad`}` : "Never"),
        kv("Original on HF", r.original?.state?.replaceAll("_", " ") || "Unknown")),
      r.bad_parts?.length > 0 && noticeBox({
        tone: "bad",
        title: `${countLabel(r.bad_parts.length, "damaged or missing part", "damaged or missing parts")}`,
        body: r.bad_parts.map((b) => `${b.path} (part ${b.idx + 1}: ${b.problem})`).join("; "),
      })
    );
  }).catch((e) => {
    if (box.isConnected) box.replaceChildren(h("p", { class: "page-subtitle text-bad" }, e.message));
  });

  return h("div", { class: "panel" },
    h("div", { class: "section-head" },
      h("h2", {}, "Integrity Diagnostics"),
      h("div", { class: "badges" },
        m.status !== "incomplete" && ctx.starterButton("Quick scan", { action: "scan", id: m.id }, errors, false),
        ctx.starterButton("Check original", { action: "check", id: m.id }, errors, false))),
    box,
    errors);
}

function renderVersionsPanel(m) {
  const section = h("div", { class: "panel", hidden: true },
    h("div", { class: "section-head" }, h("h2", {}, "Other Revisions in Local Vault")));
  const list = h("ul", { class: "model-list mt-2" });
  section.append(list);

  fetchVersions(m.id).then(({ versions }) => {
    if (!section.isConnected || !Array.isArray(versions) || versions.length < 2) return;
    const ids = versions.map((v) => v.id);
    list.replaceChildren(
      ...versions.filter((v) => v.id !== m.id).reverse().map((v) => {
        const diffBox = h("div", { class: "mt-2", role: "status" });
        const pair = ids.indexOf(v.id) < ids.indexOf(m.id) ? [v.id, m.id] : [m.id, v.id];
        return h("li", { class: "model-row" },
          h("div", { class: "model-row-top" },
            h("a", { class: "model-title", href: `#/model?id=${v.id}` }, `Archived ${dayDate(v.created)}`),
            h("div", { class: "badges" },
              archiveStateBadge(v.status),
              h("span", { class: "num mono" }, humanBytes(v.size)),
              h("button", {
                type: "button",
                class: "sm",
                onclick: async () => {
                  diffBox.replaceChildren(h("p", { class: "page-subtitle" }, "Comparing revisions..."));
                  try {
                    const d = await fetchCompare(pair[0], pair[1]);
                    diffBox.replaceChildren(
                      h("p", { class: "text-sm" }, `${countLabel(d.same, "file", "files")} identical · ${d.added.length} added · ${d.removed.length} removed · ${d.changed.length} changed${d.card_changed ? " · model card changed" : ""}`)
                    );
                  } catch (e) {
                    diffBox.replaceChildren(h("p", { class: "text-bad text-sm" }, e.message));
                  }
                },
              }, "Compare revisions"))),
          h("p", { class: "facts m-0" },
            v.commit === m.commit ? "Same commit" : `Commit ${v.commit.slice(0, 12)}`,
            (v.quantizations?.length || v.formats?.length) ? ` · ${(v.quantizations?.length ? v.quantizations : v.formats).join(", ")}` : ""),
          diffBox);
      })
    );
    section.hidden = false;
  }).catch(() => {});
  return section;
}

let rememberedFolder = "";

export async function renderLocalModelView(ctx, query) {
  const rawId = query.get("id") || "1";
  const m = await fetchLocalModel(rawId);

  const actionErrors = h("div", { role: "alert" });
  const restoreErrors = h("div", { role: "alert" });
  const copyErrors = h("div", { role: "alert" });

  const uploaded = typeof m.uploaded === "number" ? m.uploaded : (m.parts || []).reduce((a, b) => a + b, 0);
  const actionMeta = {
    incomplete: ["Resume Upload", "continue", `Storing ${m.repo}`, `${humanBytes(uploaded)} of ${humanBytes(m.size)} uploaded. Resumes uploading remaining parts cleanly.`],
    damaged: ["Repair damaged parts", "repair", `Repairing ${m.repo}`, "Re-uploads damaged or missing parts from intact local/original copies."],
    stored: ["Verify archive", "verify", `Verifying ${m.repo}`, `Downloads all ${humanBytes(m.size)} from Telegram and compares every file SHA-256.`],
    verified: ["Verify again", "verify", `Verifying ${m.repo}`, `Last verified ${shortDate(m.verified_at)}. Re-checks all ${humanBytes(m.size)} from Telegram.`],
  }[m.status];

  const primaryButton = m.status === "damaged"
    ? h("button", {
      type: "button",
      class: "primary",
      "data-starts": "1",
      onclick: () => openConfirmDialog({
        title: `Repair ${m.repo}?`,
        description: "Reads Telegram parts and replaces damaged or missing chunks from intact second copies or source repository.",
        confirmLabel: "Start repair",
        onConfirm: () => ctx.runJob({ action: "repair", id: m.id }, actionErrors),
      }),
    }, actionMeta[0])
    : ctx.starterButton(actionMeta[0], { action: actionMeta[1], id: m.id }, actionErrors, m.status !== "verified");

  const folderInput = h("input", {
    type: "text",
    id: "restore-folder",
    value: rememberedFolder,
    placeholder: "E:\\RestoredModels",
    autocomplete: "off",
    spellcheck: "false",
    oninput: (e) => { rememberedFolder = e.target.value; },
  });
  const replaceBox = h("input", { type: "checkbox", id: "restore-replace" });

  function launchFolderAction(action) {
    const body = { action, id: m.id, folder: folderInput.value, replace: replaceBox.checked };
    if (replaceBox.checked) {
      openConfirmDialog({
        title: "Replace mismatching destination files?",
        description: `Writes ${humanBytes(m.size)} to ${folderInput.value || "(empty path)"} and overwrites destination files whose hashes differ.`,
        confirmLabel: action === "restore" ? "Restore & replace" : "Export & replace",
        danger: true,
        onConfirm: () => ctx.runJob(body, restoreErrors),
      });
    } else {
      ctx.runJob(body, restoreErrors);
    }
  }

  let fileSearch = "";
  let fileLimit = 25;
  const filesTableBody = h("tbody");
  const filesSummary = h("span", { class: "muted-meta", role: "status" });
  const filesMoreBtn = h("button", {
    type: "button",
    class: "sm",
    hidden: true,
    onclick: () => {
      fileLimit += 25;
      redrawFiles();
    },
  }, "Show more files");
  const sortedFiles = (m.files || []).slice().sort((a, b) => b.size - a.size);

  function redrawFiles() {
    const q = fileSearch.trim().toLowerCase();
    const matches = sortedFiles.filter((f) => !q || f.path.toLowerCase().includes(q) || (f.hash || "").toLowerCase().includes(q));
    const shown = matches.slice(0, fileLimit);
    filesMoreBtn.hidden = matches.length <= fileLimit;
    filesSummary.textContent = matches.length
      ? `Showing ${shown.length} of ${matches.length} · ${humanBytes(matches.reduce((s, f) => s + f.size, 0))}`
      : "No matching files.";
    filesTableBody.replaceChildren(
      ...shown.map((f) =>
        h("tr", {},
          h("td", {},
            h("div", { class: "mono text-strong" }, f.path),
            f.hash && h("div", { class: "checksum mt-1" },
              h("details", {},
                h("summary", {}, f.hash.length === 64 ? "SHA-256 checksum" : "Git SHA-1 checksum"),
                h("code", { class: "mono" }, f.hash)))),
          h("td", { class: "td-num" }, humanBytes(f.size)),
          h("td", { class: "td-num" }, f.parts === f.needed ? `${f.parts}/${f.needed}` : `${f.parts} of ${f.needed}`)))
    );
  }
  redrawFiles();

  const cardBody = h("div", { class: "mt-2" });
  const cardBtn = h("button", {
    type: "button",
    class: "sm",
    onclick: async () => {
      cardBtn.disabled = true;
      cardBody.replaceChildren(h("p", { class: "page-subtitle" }, "Loading saved model card..."));
      try {
        const card = await fetchSavedCard(m.id);
        cardBody.replaceChildren(
          card.text === null
            ? h("p", { class: "page-subtitle" }, "No readable model card stored for this revision yet.")
            : [
              card.at && h("p", { class: "page-subtitle mb-1" }, `Captured ${shortDate(card.at)} (${card.from === "archive" ? "extracted from archive" : "Hugging Face snapshot"}).`),
              h("pre", { class: "card-box mono", tabindex: "0" }, card.text),
            ]
        );
        cardBtn.hidden = card.text !== null;
      } catch (e) {
        cardBody.replaceChildren(h("p", { class: "page-subtitle text-bad" }, e.message));
      } finally {
        cardBtn.disabled = false;
      }
    },
  }, "Read saved model card");

  const manifestLabel = m.manifest_version === 1
    ? badge("Manifest v1", "warn")
    : m.manifest_version === 2
      ? badge("Manifest v2", "info")
      : badge("Legacy SQLite entry", "neutral");

  const specsContainer = h("div", { class: "kv-grid" },
    kv("Formats", m.formats?.join(", ") || inferFormatFromFiles(m.files)),
    kv("Architecture", m.facts?.architecture || "Unknown"),
    kv("Parameters", m.facts?.parameters ? brief.format(m.facts.parameters) : "Unknown"),
    kv("Context length", m.facts?.context ? `${whole.format(m.facts.context)} tokens` : "Unknown"),
    m.quantizations?.length > 0 && kv("GGUF variants", m.quantizations.join(", ")),
    m.formats?.includes("Safetensors") && m.facts?.precision?.length > 0 && kv("Tensor types", m.facts.precision.join(", ")),
    m.facts?.quantized_with && kv("Quantization method", m.facts.quantized_with),
    m.facts?.author && kv("Publisher", m.facts.author),
    m.facts?.base && kv("Base model", m.facts.base),
    kv("Source licence", m.license || "Not stated"),
    kv("Gated repo", m.gated === true ? "Yes (HF terms)" : m.gated === false ? "No" : "Unknown"),
    kv("Inventory SHA-256", m.inventory_sha256 ? shortHash(m.inventory_sha256, 20) : "Null (v1 / legacy)"),
    kv("Storage binding rev", m.binding_revision ? `Binding rev ${m.binding_revision}` : "None recorded"));

  fetchDetails(m.id).then((d) => {
    if (!specsContainer.isConnected || !d?.facts) return;
    if (d.facts.base) {
      const baseKv = [...specsContainer.querySelectorAll(".kv-item")].find((el) => el.firstChild?.textContent === "Base model");
      if (baseKv) {
        baseKv.lastChild.replaceChildren(
          h("a", { href: `https://huggingface.co/${d.facts.base}`, target: "_blank", rel: "noopener noreferrer" }, d.facts.base)
        );
      }
    }
  }).catch(() => {});

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("div", { class: "badges mb-1" },
          badge(`Archive #${m.id}`, "neutral"),
          archiveStateBadge(m.status),
          m.category && badge(categoryLabel(m.category), "cat"),
          m.uncensored && badge("Uncensored", "warn"),
          manifestLabel,
          m.important && badge("Important", "ok")),
        h("h1", {}, m.repo),
        h("p", { class: "page-subtitle mono" },
          `${m.archive_id ? `archive_id ${m.archive_id} · ` : ""}commit ${shortHash(m.commit, 12)}`)),
      h("div", { class: "page-actions" },
        h("a", {
          class: "btn",
          href: `https://huggingface.co/${m.repo}/tree/${m.commit}`,
          target: "_blank",
          rel: "noopener noreferrer",
        }, "Hugging Face revision"),
        h("button", {
          type: "button",
          onclick: async () => {
            try {
              await setMark(m.repo, !m.important);
              showToast(m.important ? "Removed bookmark" : "Bookmarked model locally");
              ctx.refresh();
            } catch (e) {
              showToast(e.message);
            }
          },
        }, m.important ? "Unmark" : "Bookmark"),
        h("a", { class: "btn", href: "#/vault" }, "Local Vault"))),

    h("div", { class: "panel" },
      h("div", { class: "section-head" },
        h("h2", {}, "Telegram Storage Coverage & Action"),
        h("span", { class: "num mono text-strong" }, `${humanBytes(m.size)} · ${countLabel(m.parts.length, "part", "parts")}`)),
      partStrip(m, true),
      h("div", { class: "page-actions mt-3" },
        primaryButton,
        h("span", { class: "page-subtitle m-0" }, actionMeta[3])),
      ctx.busyNote(actionMeta[2]),
      actionErrors),

    h("div", { class: "split-grid section" },
      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Technical Specifications & Provenance"),
            badge("Local vault.db", "neutral")),
          specsContainer),

        renderHealthCheckPanel(ctx, m),

        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, `File Inventory (${sortedFiles.length})`),
            filesSummary),
          sortedFiles.length > 5 && h("div", { class: "toolbar" },
            h("div", { class: "field grow" },
              h("label", { for: "model-file-filter" }, "Filter files or checksums"),
              h("input", {
                type: "search",
                id: "model-file-filter",
                placeholder: "e.g. Q4_K_M or SHA-256 prefix",
                oninput: (e) => {
                  fileSearch = e.target.value;
                  fileLimit = 25;
                  redrawFiles();
                },
              }))),
          h("div", { class: "table-wrap" },
            h("table", {},
              h("thead", {},
                h("tr", {},
                  h("th", {}, "Path & Digest"),
                  h("th", { class: "td-num" }, "Size"),
                  h("th", { class: "td-num" }, "Parts"))),
              filesTableBody)),
          h("div", { class: "page-actions mt-2" }, filesMoreBtn)),

        renderVersionsPanel(m),

        h("div", { class: "panel" },
          h("div", { class: "section-head" }, h("h2", {}, "Verification History & Timeline")),
          m.verification_runs?.length > 0 && h("div", { class: "mb-3" },
            m.verification_runs.slice(0, 3).map((vr) =>
              noticeBox({
                tone: vr.result === "passed" ? "ok" : "bad",
                title: `Verification run: ${vr.result.toUpperCase()} (${vr.tool_version})`,
                body: `Checked ${vr.checked_files} file(s), ${vr.checked_parts} part(s), ${humanBytes(vr.checked_bytes)} on ${shortDate(vr.recorded_at)}${vr.failure_summary ? ` — ${vr.failure_summary}` : ""}.`,
              }))),
          h("ul", { class: "model-list" },
            m.timeline.map((ev) =>
              h("li", { class: "model-row" },
                h("div", { class: "model-row-top" },
                  h("strong", {}, ev.word),
                  h("span", { class: "num muted-meta" }, shortDate(ev.at))),
                (ev.detail || ev.checks > 1) && h("p", { class: "page-subtitle m-0" },
                  [ev.detail, ev.checks > 1 ? `(${ev.checks} checks, last ${shortDate(ev.until)})` : ""].filter(Boolean).join(" ")))))),

        h("div", { class: "panel" },
          h("div", { class: "section-head" }, h("h2", {}, "Saved Model Card")),
          cardBtn,
          cardBody)),

      h("div", {},
        renderCategoryPanel(ctx, m),

        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Restore & Second Copy Export"),
            badge("Local PC action", "info")),
          m.status === "incomplete"
            ? noticeBox({
              tone: "warn",
              title: "Draft archive incomplete",
              body: "Resume uploading remaining Telegram parts before restoring or exporting a second copy.",
            })
            : [
              h("p", { class: "page-subtitle mb-2" }, `Writes ${humanBytes(m.size)} locally from Telegram or second copies and checks every file hash.`),
              h("div", { class: "field" },
                h("label", { for: "restore-folder" }, "Destination folder (absolute path)"),
                folderInput),
              h("label", { class: "checkbox-inline mt-2 mb-2", for: "restore-replace" },
                replaceBox,
                "Replace destination files whose hashes differ"),
              h("div", { class: "page-actions" },
                h("button", {
                  type: "button",
                  class: m.status === "verified" ? "primary" : "",
                  "data-starts": "1",
                  onclick: () => launchFolderAction("restore"),
                }, "Restore to folder"),
                h("button", {
                  type: "button",
                  "data-starts": "1",
                  onclick: () => launchFolderAction("export"),
                }, "Export second copy")),
              ctx.busyNote(`Restoring ${m.repo}`),
              ctx.busyNote(`Copying to a drive: ${m.repo}`),
              restoreErrors,
            ]),

        m.status !== "incomplete" && renderPublishPanel(ctx, m),

        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Device-Local Second Copies"),
            badge("Private · local PC only", "warn")),
          m.copies.length === 0
            ? h("p", { class: "page-subtitle" }, "No external drive or private Hugging Face mirror recorded yet.")
            : [
              h("ul", { class: "model-list mb-2" },
                m.copies.map((c) =>
                  h("li", { class: "model-row" },
                    h("div", { class: "model-row-top" },
                      h("strong", {}, c.kind === "drive" ? "External drive copy" : "Private Hugging Face mirror"),
                      badge(c.status, c.status === "ready" ? "ok" : c.status === "damaged" ? "bad" : "warn")),
                    h("div", { class: "mono local-only-line" }, c.location)))),
              ctx.starterButton("Check second copies", { action: "copies", id: m.id }, copyErrors, false),
              ctx.busyNote(`Checking second copies of ${m.repo}`),
              copyErrors,
            ]))),
  ];
}

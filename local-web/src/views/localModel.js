import {
  fetchCard,
  fetchLocalModel,
  fetchPublishing,
  openGithubSetup,
  setMark,
} from "../api.js";
import {
  archiveStateBadge,
  badge,
  countLabel,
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

function renderPublishPanel(ctx, m) {
  const body = h("div", {}, h("p", { class: "page-subtitle", role: "status" }, "Checking GitHub publishing status..."));
  const problem = h("div", { role: "alert" });

  function actionBtn(label, action, title, message, primary = false) {
    return h("button", {
      type: "button",
      class: primary ? "primary" : "",
      "data-starts": "1",
      disabled: ctx.isJobRunning(),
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
            status.textContent = "A GitHub setup page is opening in your browser. Reload once configured.";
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
        h("p", { class: "page-subtitle mb-2" }, "Share verified archives publicly from a dedicated GitHub repository without exposing your Telegram channel."),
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
          `Deletes public release assets for ${m.repo} from ${pub.repo} on GitHub. Your private Telegram archive stays untouched.`
        )
      );
      return;
    }
    if (pub.blocked && pub.blocked[m.id]) {
      body.replaceChildren(
        h("p", { class: "page-subtitle" }, `Blocked from public release: ${pub.blocked[m.id]}`)
      );
      return;
    }
    body.replaceChildren(
      h("p", { class: "page-subtitle mb-2" }, `Streams ${humanBytes(m.size)} from Telegram into ${pub.repo} and sets it public only after every checksum matches.`),
      actionBtn(
        "Make public on GitHub",
        "publish",
        `Publish ${m.repo} to ${pub.repo}?`,
        `Anyone will be able to download ${m.repo} (${humanBytes(m.size)}) from GitHub. Requires upload bandwidth and uses your PC's configured GitHub repo.`,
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

let rememberedFolder = "";

export async function renderLocalModelView(ctx, query) {
  const rawId = query.get("id") || "1";
  const m = await fetchLocalModel(rawId);

  const actionErrors = h("div", { role: "alert" });
  const restoreErrors = h("div", { role: "alert" });
  const copyErrors = h("div", { role: "alert" });
  const historyErrors = h("div", { role: "alert" });

  const uploaded = typeof m.uploaded === "number" ? m.uploaded : (m.parts || []).reduce((a, b) => a + b, 0);
  const actionMeta = {
    incomplete: ["Resume Upload", "continue", `Storing ${m.repo}`, `${humanBytes(uploaded)} of ${humanBytes(m.size)} uploaded. Resumes uploading remaining parts to Telegram cleanly.`],
    damaged: ["Repair damaged parts", "repair", `Repairing ${m.repo}`, "Checks damaged Telegram parts against intact local/original copies and re-uploads."],
    stored: ["Verify archive", "verify", `Verifying ${m.repo}`, `Downloads all ${humanBytes(m.size)} from Telegram and compares every file SHA-256.`],
    verified: ["Verify again", "verify", `Verifying ${m.repo}`, `Last verified ${shortDate(m.verified_at)}. Verifying re-reads all ${humanBytes(m.size)} from Telegram.`],
  }[m.status];

  const primaryButton = m.status === "damaged"
    ? h("button", {
      type: "button",
      class: "primary",
      "data-starts": "1",
      disabled: ctx.isJobRunning(),
      onclick: () => openConfirmDialog({
        title: `Repair ${m.repo}?`,
        description: "Reads back parts from Telegram and replaces bad/missing messages from your intact copies or source repository.",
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
        title: `Replace mismatching destination files?`,
        description: `Writes ${humanBytes(m.size)} to ${folderInput.value || "(empty path)"} and replaces existing files whose hashes differ.`,
        confirmLabel: action === "restore" ? "Restore & replace" : "Export & replace",
        danger: true,
        onConfirm: () => ctx.runJob(body, restoreErrors),
      });
    } else {
      ctx.runJob(body, restoreErrors);
    }
  }

  const cardBody = h("div", { class: "mt-2" });
  const cardBtn = h("button", {
    type: "button",
    class: "sm",
    onclick: async () => {
      cardBtn.disabled = true;
      cardBody.replaceChildren(h("p", { class: "page-subtitle" }, "Reading model card..."));
      try {
        const card = await fetchCard(m.repo);
        cardBody.replaceChildren(
          card.text === null
            ? h("p", { class: "page-subtitle" }, "No readable model card found on Hugging Face.")
            : h("pre", { class: "card-box mono", tabindex: "0" }, card.text)
        );
        cardBtn.hidden = card.text !== null;
      } catch (e) {
        cardBody.replaceChildren(h("p", { class: "page-subtitle text-bad" }, e.message));
      } finally {
        cardBtn.disabled = false;
      }
    },
  }, "Read model card on Hugging Face");

  const manifestLabel = m.manifest_version === 1
    ? badge("Legacy Manifest v1 (local-only in Milestone E)", "warn")
    : m.manifest_version === 2
      ? badge("Manifest v2", "info")
      : badge("Legacy SQLite entry (no snapshot)", "neutral");

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("div", { class: "badges mb-1" },
          badge(`Local Vault #${m.id}`, "neutral"),
          archiveStateBadge(m.status),
          manifestLabel,
          m.important && badge("Important", "ok")),
        h("h1", {}, m.repo),
        h("p", { class: "page-subtitle mono" },
          `${m.archive_id ? `archive_id ${m.archive_id} · ` : ""}commit ${shortHash(m.commit, 12)}`)),
      h("div", { class: "page-actions" },
        h("button", {
          type: "button",
          onclick: async () => {
            try {
              await setMark(m.repo, !m.important);
              showToast(m.important ? "Removed important mark" : "Marked model important locally");
              ctx.refresh();
            } catch (e) {
              showToast(e.message);
            }
          },
        }, m.important ? "Unmark important" : "Mark important"),
        h("a", { class: "btn", href: "#/vault" }, "All local archives"))),

    h("div", { class: "panel" },
      h("div", { class: "section-head" },
        h("h2", {}, "Telegram Part Coverage & Next Action"),
        h("span", { class: "num mono" }, `${humanBytes(m.size)} · ${countLabel(m.parts.length, "uploaded part", "uploaded parts")}`)),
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
            h("h2", {}, "Archive Metadata & Specifications"),
            badge("Local vault.db truth", "neutral")),
          h("div", { class: "kv-grid" },
            kv("File formats", m.formats?.join(", ") || inferFormatFromFiles(m.files)),
            kv("Architecture", m.facts?.architecture || "Unknown"),
            kv("Parameters", m.facts?.parameters?.toLocaleString() || "Unknown"),
            kv("Context length", m.facts?.context ? `${m.facts.context.toLocaleString()} tokens` : "Unknown"),
            m.quantizations?.length > 0 && kv("GGUF variants", m.quantizations.join(", ")),
            m.formats?.includes("Safetensors") && m.facts?.precision?.length > 0 &&
              kv("Tensor types", m.facts.precision.join(", ")),
            kv("Source license", m.license || "Not stated"),
            kv("Gated repo", m.gated === true ? "Yes (HF terms required)" : m.gated === false ? "No" : "Unknown"),
            kv("Inventory SHA-256", m.inventory_sha256 ? shortHash(m.inventory_sha256, 20) : "Null (v1 / legacy)"),
            kv("Storage binding rev", m.binding_revision ? `Binding rev ${m.binding_revision}` : "None recorded"))),

        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, `Local File Inventory (${m.files.length})`),
            badge("Local SQLite", "neutral")),
          h("div", { class: "table-wrap" },
            h("table", {},
              h("thead", {},
                h("tr", {},
                  h("th", {}, "Path"),
                  h("th", { class: "td-num" }, "Size"),
                  h("th", {}, "Digest"),
                  h("th", { class: "td-num" }, "Parts"))),
              h("tbody", {},
                m.files.map((f) =>
                  h("tr", {},
                    h("td", { class: "mono" }, f.path),
                    h("td", { class: "td-num" }, humanBytes(f.size)),
                    h("td", { class: "mono" }, f.sha256 ? `sha256:${shortHash(f.sha256, 12)}` : f.git_sha1 ? `git:${shortHash(f.git_sha1, 10)}` : "None"),
                    h("td", { class: "td-num" }, f.parts === f.needed ? `${f.parts}/${f.needed}` : `${f.parts} of ${f.needed}`))))))),

        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Verification Runs & Timeline"),
            h("div", { class: "badges" },
              m.status !== "incomplete" && ctx.starterButton("Check original", { action: "check", id: m.id }, historyErrors, false))),
          m.verification_runs && m.verification_runs.length > 0 && h("div", { class: "mb-3" },
            m.verification_runs.slice(0, 3).map((vr) =>
              noticeBox({
                tone: vr.result === "passed" ? "ok" : "bad",
                title: `Verification run: ${vr.result.toUpperCase()} (${vr.tool_version})`,
                body: `Checked ${vr.checked_files} file(s), ${vr.checked_parts} part(s), ${humanBytes(vr.checked_bytes)} on ${shortDate(vr.recorded_at)}${vr.failure_summary ? ` — ${vr.failure_summary}` : ""}.`,
              }))),
          historyErrors,
          h("ul", { class: "model-list" },
            m.timeline.map((ev) =>
              h("li", { class: "model-row" },
                h("div", { class: "model-row-top" },
                  h("strong", {}, ev.word),
                  h("span", { class: "num muted-meta" }, shortDate(ev.at))),
                (ev.detail || ev.checks > 1) && h("p", { class: "page-subtitle" },
                  [ev.detail, ev.checks > 1 ? `(${ev.checks} checks, last ${shortDate(ev.until)})` : ""].filter(Boolean).join(" "))))))),

      h("div", {},
        h("div", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Restore & Export to Folder"),
            badge("Local PC action", "info")),
          m.status === "incomplete"
            ? noticeBox({
              tone: "warn",
              title: "Draft archive incomplete",
              body: "Complete uploading all Telegram parts before restoring or making a second copy.",
            })
            : [
              h("p", { class: "page-subtitle mb-2" }, `Writes ${humanBytes(m.size)} locally from Telegram or intact second copies and checks every file hash.`),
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
                  disabled: ctx.isJobRunning(),
                  onclick: () => launchFolderAction("restore"),
                }, "Restore to folder"),
                h("button", {
                  type: "button",
                  "data-starts": "1",
                  disabled: ctx.isJobRunning(),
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
            ? h("p", { class: "page-subtitle" }, "No drive or private Hugging Face mirror recorded yet.")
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
            ],
          m.outbox_rows && m.outbox_rows.length > 0 && h("p", { class: "page-subtitle mt-2" },
            `Local outbox tracks ${countLabel(m.outbox_rows.length, "sanitized event", "sanitized events")} (${m.outbox_rows.map((r) => `${r.entity_kind}:${r.state}`).join(", ")}).`)),

        h("div", { class: "panel" },
          h("div", { class: "section-head" }, h("h2", {}, "Model Card")),
          cardBtn,
          cardBody))),
  ];
}

import { fetchCard, fetchInspect, fetchPublishing } from "../api.js";
import { badge, categoryPicker, countLabel, h, humanBytes, noticeBox } from "../components/ui.js";

const brief = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const whole = new Intl.NumberFormat("en");

export async function renderAddView(ctx, query) {
  const rawLink = query.get("link") || "";
  if (!rawLink.trim()) {
    return [
      h("div", { class: "page-head" },
        h("h1", {}, "Inspect & Store Model"),
        h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),
      noticeBox({
        tone: "info",
        title: "Enter a Hugging Face link in Local Vault or choose a model from Find Models",
        body: "ModelVault shows the versions and sizes first, then you choose what to store.",
      }),
    ];
  }

  const [info, pub] = await Promise.all([
    fetchInspect(rawLink),
    fetchPublishing().catch(() => ({ repo: "", public: [], blocked: {} })),
  ]);
  const publishReady = Boolean(pub.repo);
  const errors = h("div", { role: "alert" });
  const boxes = info.choices.map((c, idx) =>
    h("input", {
      type: "checkbox",
      id: `add-pick-${idx}`,
      checked: c.suggested,
      onchange: updateEstimate,
    })
  );
  const thenVerifyBox = h("input", { type: "checkbox", id: "add-then-verify", onchange: updateEstimate });
  const thenPublishBox = h("input", { type: "checkbox", id: "add-then-publish", onchange: updateEstimate, disabled: !publishReady });
  const estimateEl = h("p", { class: "page-subtitle" });

  let catPicker = null;
  const startBtn = ctx.starterButton(
    "",
    () => ({
      action: "archive",
      repo: info.repo,
      commit: info.commit,
      then_verify: thenVerifyBox.checked,
      then_publish: thenPublishBox.checked && !thenPublishBox.disabled,
      picks: info.choices.filter((_, idx) => boxes[idx].checked).map((c) => c.name),
      ...(catPicker ? catPicker.value() : {}),
    }),
    errors,
    true
  );

  function updateEstimate() {
    const picked = info.choices.filter((_, idx) => boxes[idx].checked);
    const total = info.small.size + picked.reduce((acc, c) => acc + c.size, 0);
    const none = info.choices.length > 0 && picked.length === 0;
    const missingCat = Boolean(catPicker) && !catPicker.value().category;
    startBtn.dataset.off = none || missingCat ? "1" : "";
    startBtn.disabled = none || missingCat;
    startBtn.textContent = none
      ? "Choose at least one variant"
      : missingCat
        ? "Choose category first"
        : `Store ${humanBytes(total)} in Telegram`;
    const pubNote = thenPublishBox.checked && !thenPublishBox.disabled
      ? (pub.repo ? ` Then it will be made public on GitHub (${pub.repo}).` : " Then it will be made public on GitHub.")
      : "";
    estimateEl.textContent = none
      ? "Choose at least one version to see how much will be uploaded."
      : missingCat
        ? "Choose a category on the right. Hugging Face doesn't say what kind of model this is."
        : `${humanBytes(total)} to archive · about ${humanBytes(total * (thenVerifyBox.checked ? 3 : 2))} total transfer (${thenVerifyBox.checked ? "upload + full verification" : "Hugging Face -> PC -> Telegram"}).${pubNote} Streams cleanly without writing weights to disk.`;
  }

  catPicker = info.category ? categoryPicker("add-category", info.category, updateEstimate) : null;
  updateEstimate();

  const cardBody = h("div", { class: "mt-2" });
  const cardBtn = h("button", {
    type: "button",
    onclick: async () => {
      cardBtn.disabled = true;
      cardBody.replaceChildren(h("p", { class: "page-subtitle" }, "Reading model card from Hugging Face..."));
      try {
        const card = await fetchCard(info.repo);
        cardBody.replaceChildren(
          card.text === null
            ? h("p", { class: "page-subtitle" }, "There is no readable model card for this repository.")
            : h("pre", { class: "card-box mono", tabindex: "0" }, card.text)
        );
        cardBtn.hidden = card.text !== null;
      } catch (e) {
        cardBody.replaceChildren(h("p", { class: "page-subtitle text-bad", role: "alert" }, e.message));
      } finally {
        cardBtn.disabled = false;
      }
    },
  }, "Read model card on Hugging Face");

  const meta = info.facts || {};

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("div", { class: "badges mb-1" },
          badge(`Licence: ${info.license || "not stated"}`, "neutral"),
          meta.architecture && badge(meta.architecture, "neutral"),
          meta.parameters && badge(`${brief.format(meta.parameters)} params`, "info"),
          meta.context && badge(`${whole.format(meta.context)} tokens`, "neutral"),
          h("span", { class: "badge mono" }, info.commit.slice(0, 12)),
          info.gated && badge("Accept the terms on Hugging Face first", "warn")),
        h("h1", {}, info.repo),
        h("p", { class: "page-subtitle" }, meta.task ? `Task: ${meta.task.replaceAll("-", " ")}` : "Choose what to store.")),
      h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),

    h("div", { class: "split-grid" },
      h("div", {},
        h("section", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Versions"),
            badge(`Included: ${countLabel(info.small.count, "config file", "config files")} (${humanBytes(info.small.size)})`, "neutral")),
          info.choices.length === 0
            ? h("p", { class: "page-subtitle" }, "This repository contains only small configuration/tokenizer files.")
            : h("ul", { class: "model-list" },
              info.choices.map((c, idx) =>
                h("li", { class: "model-row" },
                  h("label", { class: "model-row-top checkbox-inline", for: `add-pick-${idx}` },
                    h("span", { class: "checkbox-inline" },
                      boxes[idx],
                      h("strong", {}, c.name),
                      c.formats?.length > 0 && badge([...c.formats, ...c.quantizations,
                        ...(c.formats.includes("Safetensors") ? meta.precision || [] : [])].join(" · "), "neutral"),
                      c.count > 1 && h("span", { class: "muted-meta" }, `(${c.count} files)`),
                      c.suggested && badge("Suggested", "ok")),
                    h("span", { class: "num mono" }, humanBytes(c.size))))))),

        h("section", { class: "panel mt-3" },
          h("div", { class: "section-head" }, h("h2", {}, "Model Card")),
          cardBtn,
          cardBody)),

      h("div", {},
        h("section", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Store in Telegram"),
            badge("Nothing saved on this PC", "ok")),
          catPicker && h("div", { class: "grid mb-3" }, ...catPicker.nodes),
          h("label", { class: "checkbox-inline mb-2", for: "add-then-verify" },
            thenVerifyBox,
            "Verify every part right after archiving"),
          h("label", { class: "checkbox-inline mb-2", for: "add-then-publish" },
            thenPublishBox,
            publishReady ? `Also make this model public on GitHub${pub.repo ? ` (${pub.repo})` : ""}` : "Also make this model public on GitHub (set up public downloads first)"),
          !publishReady && h("p", { class: "page-subtitle mb-2" }, "Public publishing isn't set up on this PC yet. The archive will still go to Telegram."),
          estimateEl,
          h("div", { class: "page-actions mt-3" }, startBtn),
          ctx.busyNote(`Storing ${info.repo}`),
          errors))),
  ];
}

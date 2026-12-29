import { fetchCard, fetchInspect } from "../api.js";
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
        body: "ModelVault inspects repository metadata, commits, and hashes before streaming directly from Hugging Face to Telegram.",
      }),
    ];
  }

  const info = await fetchInspect(rawLink);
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
  const estimateEl = h("p", { class: "page-subtitle" });

  let catPicker = null;
  const startBtn = ctx.starterButton(
    "",
    () => ({
      action: "archive",
      repo: info.repo,
      commit: info.commit,
      then_verify: thenVerifyBox.checked,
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
    estimateEl.textContent = none
      ? "Select at least one weight variant to calculate streaming bandwidth."
      : missingCat
        ? "Choose a Telegram category on the right (Hugging Face did not state one for this repository)."
        : `${humanBytes(total)} to archive · about ${humanBytes(total * (thenVerifyBox.checked ? 3 : 2))} total transfer (${thenVerifyBox.checked ? "upload + full verification" : "Hugging Face -> PC -> Telegram"}). Streams cleanly without writing weights to disk.`;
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
          info.gated && badge("Gated — accept terms on HF first", "warn")),
        h("h1", {}, info.repo),
        h("p", { class: "page-subtitle" }, meta.task ? `Task: ${meta.task.replaceAll("-", " ")}` : "Repository inspection completed via Hugging Face API.")),
      h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),

    h("div", { class: "split-grid" },
      h("div", {},
        h("section", { class: "panel" },
          h("div", { class: "section-head" },
            h("h2", {}, "Selectable Weight Variants"),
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
            badge("Streams in memory", "ok")),
          catPicker && h("div", { class: "grid mb-3" }, ...catPicker.nodes),
          h("label", { class: "checkbox-inline mb-2", for: "add-then-verify" },
            thenVerifyBox,
            "Verify every part right after archiving"),
          estimateEl,
          h("div", { class: "page-actions mt-3" }, startBtn),
          ctx.busyNote(`Storing ${info.repo}`),
          errors))),
  ];
}

import { fetchCard, fetchInspect } from "../api.js";
import { badge, countLabel, h, humanBytes, noticeBox } from "../components/ui.js";

export async function renderAddView(ctx, query) {
  const rawLink = query.get("link") || "";
  if (!rawLink.trim()) {
    return [
      h("div", { class: "page-head" },
        h("h1", {}, "Inspect & Store Model"),
        h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),
      noticeBox({
        tone: "info",
        title: "Enter a Hugging Face link in Local Vault or pick a model from Find Models",
        body: "ModelVault inspects repository files and hashes before streaming directly from Hugging Face to your private Telegram channel.",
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
  const estimateEl = h("p", { class: "page-subtitle" });

  const startBtn = ctx.starterButton(
    "",
    () => ({
      action: "archive",
      repo: info.repo,
      commit: info.commit,
      picks: info.choices.filter((_, idx) => boxes[idx].checked).map((c) => c.name),
    }),
    errors,
    true
  );

  function updateEstimate() {
    const picked = info.choices.filter((_, idx) => boxes[idx].checked);
    const total = info.small.size + picked.reduce((acc, c) => acc + c.size, 0);
    const none = info.choices.length > 0 && picked.length === 0;
    startBtn.dataset.off = none ? "1" : "";
    startBtn.disabled = none || ctx.isJobRunning();
    startBtn.textContent = none ? "Choose at least one version" : `Store ${humanBytes(total)} in Telegram`;
    estimateEl.textContent = none
      ? "Select at least one weight version to estimate transfer bandwidth."
      : `Transfers ~${humanBytes(total * 2)} of internet data (Hugging Face -> PC -> Telegram). Never writes model weights to disk.`;
  }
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

  return [
    h("div", { class: "page-head" },
      h("div", {},
        h("div", { class: "badges mb-1" },
          badge(`Licence: ${info.license || "not stated"}`, "neutral"),
          h("span", { class: "badge mono" }, info.commit.slice(0, 12)),
          info.gated && badge("Gated — accept terms on HF first", "warn")),
        h("h1", {}, info.repo),
        h("p", { class: "page-subtitle" }, "Repository inspection completed via Hugging Face API.")),
      h("a", { class: "btn", href: "#/vault" }, "Back to Local Vault")),

    h("section", { class: "panel" },
      h("div", { class: "section-head" },
        h("h2", {}, "Selectable Weight Versions"),
        badge(`Always included: ${countLabel(info.small.count, "small file", "small files")} (${humanBytes(info.small.size)})`, "neutral")),
      info.choices.length === 0
        ? h("p", { class: "page-subtitle mb-3" }, "This repository contains only small configuration/tokenizer files.")
        : h("ul", { class: "model-list mb-3" },
          info.choices.map((c, idx) =>
            h("li", { class: "model-row" },
              h("label", { class: "model-row-top checkbox-inline", for: `add-pick-${idx}` },
                h("span", { class: "checkbox-inline" },
                  boxes[idx],
                  h("strong", {}, c.name),
                  c.formats?.length > 0 && badge([...c.formats, ...c.quantizations,
                    ...(c.formats.includes("Safetensors") ? info.facts?.precision || [] : [])].join(" · "), "neutral"),
                  c.count > 1 && h("span", { class: "muted-meta" }, `(${c.count} files)`),
                  c.suggested && badge("Suggested", "ok")),
                h("span", { class: "num mono" }, humanBytes(c.size)))))),
      estimateEl,
      h("div", { class: "page-actions mt-3" }, startBtn),
      ctx.busyNote(`Storing ${info.repo}`),
      errors),

    h("section", { class: "panel mt-3" },
      h("div", { class: "section-head" },
        h("h2", {}, "Model Card")),
      cardBtn,
      cardBody),
  ];
}

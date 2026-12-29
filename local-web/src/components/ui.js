// Shared DOM primitives for the private ModelVault desktop UI.
// Strict rule: builds elements and text nodes via DOM APIs only; never parses HTML strings.

export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "class") node.className = v;
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, String(v));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function svgIcon(pathD, size = 16) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", pathD);
  p.setAttribute("fill", "none");
  p.setAttribute("stroke", "currentColor");
  p.setAttribute("stroke-width", "1.9");
  p.setAttribute("stroke-linecap", "round");
  p.setAttribute("stroke-linejoin", "round");
  svg.append(p);
  return svg;
}

export const ICONS = {
  vault: "M4 6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6zm4 4h8M8 14h5",
  find: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zm10 2-4.35-4.35",
  transfers: "M7 16V4m0 0L3 8m4-4 4 4M17 8v12m0 0 4-4m-4 4-4-4",
  health: "M12 3l7 3v6c0 5-3.2 8.2-7 9-3.8-.8-7-4-7-9V6l7-3zm-2.5 9.5 1.8 1.8 3.7-4.1",
  pc: "M4 5h16v11H4zM8 20h8M12 16v4",
  shared: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3.6 9h16.8M3.6 15h16.8M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18",
  sync: "M21 12a9 9 0 0 1-15.3 6.4L3 16M3 12a9 9 0 0 1 15.3-6.4L21 8",
  onboarding: "M12 15v2m-6 4h12a2 2 0 0 0 2-2v-6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2zm10-10V7a4 4 0 0 0-8 0v4",
  sheets: "M9 9h11v11H9z M5 15H4V4h11v1",
  tick: "M5 13l5 5L20 7",
};

export const CATEGORIES = [
  ["chat", "Chat"],
  ["coding", "Coding"],
  ["vision", "Vision"],
  ["image", "Image and video"],
  ["audio", "Audio"],
  ["embeddings", "Embeddings"],
  ["other", "Other"],
];
export const CATEGORY_KINDS = [...CATEGORIES, ["uncensored", "Uncensored"], ["none", "Not sorted yet"]];

export function categoryLabel(key) {
  return CATEGORY_KINDS.find(([k]) => k === key)?.[1] || "";
}

export function humanBytes(n) {
  if (n === null || n === undefined) return "Unknown";
  let v = Number(n);
  for (const u of ["B", "KB", "MB", "GB"]) {
    if (v < 1000) return u === "B" ? `${v} B` : `${v.toFixed(1)} ${u}`;
    v /= 1000;
  }
  return `${v.toFixed(2)} TB`;
}

export function shortDate(iso) {
  if (!iso) return "Never";
  try {
    return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  } catch {
    return String(iso);
  }
}

export function dayDate(iso) {
  if (!iso) return "Unknown";
  try {
    return new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });
  } catch {
    return String(iso);
  }
}

export function shortHash(value, n = 10) {
  if (!value) return "Unknown";
  return `${String(value).slice(0, n)}…`;
}

export function countLabel(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

export function badge(text, tone = "neutral") {
  return h("span", { class: `badge ${tone}` }, text);
}

export function splitRepoTitle(repo) {
  const idx = String(repo).indexOf("/");
  if (idx === -1) return [repo];
  return [h("span", { class: "model-owner" }, `${repo.slice(0, idx + 1)}`), repo.slice(idx + 1)];
}

export function withInviteLinks(text) {
  return String(text || "").split(/(https:\/\/t\.me\/\+[\w-]+)/).map((part, i) => (
    i % 2 ? h("a", { href: part, target: "_blank", rel: "noopener noreferrer" }, part) : part
  ));
}

export function archiveStateBadge(status) {
  const map = {
    verified: ["Verified", "ok"],
    stored: ["Stored (unverified)", "neutral"],
    damaged: ["Damaged", "bad"],
    incomplete: ["Incomplete draft", "warn"],
  };
  const [label, tone] = map[status] || ["Unknown state", "neutral"];
  return badge(label, tone);
}

export function partStrip(model, tall = false) {
  const parts = model.parts || [];
  const uploaded = parts.reduce((a, b) => a + b, 0);
  const label = model.status === "incomplete"
    ? `${humanBytes(uploaded)} of ${humanBytes(model.size)} in Telegram so far`
    : `${countLabel(parts.length, "part", "parts")} stored in Telegram`;

  const group = Math.ceil(parts.length / 60) || 1;
  const cells = [];
  for (let i = 0; i < parts.length; i += group) {
    const seg = h("i");
    seg.style.flexGrow = String(Math.max(1, parts.slice(i, i + group).reduce((a, b) => a + b, 0)));
    cells.push(seg);
  }
  if (model.size > uploaded) {
    const missing = h("i", { class: "missing" });
    missing.style.flexGrow = String(model.size - uploaded);
    cells.push(missing);
  }
  return h("div", {
    class: `strip ${model.status}${tall ? " tall" : ""}`,
    role: "img",
    "aria-label": label,
    title: label,
  }, cells);
}

export function noticeBox({ tone = "info", title, body, actions = [], live = null }) {
  const props = { class: `notice ${tone}` };
  if (live) props.role = live;
  return h("div", props,
    h("div", { class: "notice-body" }, h("strong", {}, title), body && h("p", {}, body)),
    actions.length > 0 && h("div", { class: "notice-actions" }, actions));
}

export function showToast(message) {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const toast = h("div", { class: "toast" },
    h("span", {}, message),
    h("button", { type: "button", class: "sm", onclick: () => toast.remove() }, "Dismiss"));
  region.replaceChildren(toast);
  setTimeout(() => {
    if (toast.isConnected) toast.remove();
  }, 4200);
}

export function openConfirmDialog({ title, description, confirmLabel = "Confirm", danger = false, onConfirm }) {
  const dialog = document.getElementById("confirm-dialog");
  if (!dialog) return;
  const trigger = document.activeElement;
  const regions = ["app-shell", "toast-region"].map((id) => document.getElementById(id)).filter(Boolean);
  const prior = regions.map((el) => Boolean(el.inert));

  const close = () => {
    regions.forEach((el, idx) => { el.inert = prior[idx]; });
    if (dialog.open) dialog.close();
    if (trigger && typeof trigger.focus === "function") trigger.focus();
  };

  dialog.replaceChildren(
    h("h2", { id: "dialog-title" }, title),
    h("p", { id: "dialog-desc", class: "page-subtitle dialog-desc" }, description),
    h("div", { class: "dialog-actions" },
      h("button", { type: "button", onclick: close }, "Cancel"),
      h("button", {
        type: "button",
        class: danger ? "danger" : "primary",
        onclick: () => {
          close();
          onConfirm();
        },
      }, confirmLabel))
  );

  dialog.oncancel = (e) => {
    e.preventDefault();
    close();
  };
  dialog.onclick = (e) => {
    if (e.target === dialog) close();
  };
  regions.forEach((el) => { el.inert = true; });
  dialog.showModal();
}

export function formatProgressNumbers(p) {
  if (!p) return "";
  const pct = p.total > 0 ? Math.max(0, Math.min(100, (100 * p.done) / p.total)).toFixed(1) : "0.0";
  if (p.unit === "items") {
    const stage = [p.label, p.stage].filter(Boolean).join(" · ");
    return `${stage ? `${stage} · ` : ""}${pct}% · ${p.done} of ${p.total} items`;
  }
  let leftText = "";
  if (p.speed >= 20_000 && p.done < p.total) {
    const minutes = Math.ceil(p.left / 60);
    const left = minutes < 90 ? `${minutes} min` : `${(minutes / 60).toFixed(1)} hours`;
    leftText = ` at ${humanBytes(p.speed)}/s, about ${left} left`;
  }
  const stage = [p.label, p.stage].filter(Boolean).join(" · ");
  return `${stage ? `${stage} · ` : ""}${pct}%, ${humanBytes(p.done)} of ${humanBytes(p.total)}${leftText}`;
}

export function retryButtonLabel(action, state) {
  if (["archive", "continue"].includes(action)) return "Resume Upload";
  return ["cancelled", "interrupted"].includes(state) ? "Resume" : "Try again";
}

export function categoryPicker(id, now, onChange) {
  const options = [...(now?.category ? [] : [["", "Choose category"]]), ...CATEGORIES];
  const sel = h("select", { id, name: id, onchange: handleChange },
    options.map(([v, text]) => h("option", { value: v, selected: v === (now?.category || "") }, text)));
  const field = h("div", { class: "field" }, h("label", { for: id }, "Telegram category"), sel);
  const free = h("input", { type: "checkbox", id: `${id}-uncensored`, checked: Boolean(now?.uncensored), onchange: handleChange });
  const tick = h("label", { class: "checkbox-inline tick-pill", for: `${id}-uncensored` }, free, "Uncensored topic");
  function handleChange() {
    field.dataset.unsaved = "1";
    onChange();
  }
  return {
    nodes: [field, tick],
    clearDirty: () => { delete field.dataset.unsaved; },
    value: () => ({ category: sel.value || null, uncensored: free.checked }),
  };
}

export function selectField(id, label, options, value, onChange) {
  const sel = h("select", { id, name: id, onchange: (e) => onChange(e.target.value) },
    options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
  return h("div", { class: "field" }, h("label", { for: id }, label), sel);
}

export function kv(k, v) {
  return h("div", { class: "kv-item" },
    h("span", { class: "kv-k" }, k),
    h("span", { class: "kv-v" }, v));
}

export function inferFormatFromFiles(files) {
  if (!Array.isArray(files) || files.length === 0) return "Unknown";
  const lower = files.map((f) => String(f.path || f).toLowerCase());
  const found = [];
  if (lower.some((p) => p.endsWith(".gguf"))) found.push("GGUF");
  if (lower.some((p) => p.endsWith(".safetensors"))) found.push("safetensors");
  if (lower.some((p) => p.endsWith(".onnx"))) found.push("ONNX");
  if (lower.some((p) => /\.(bin|pt|pth|ckpt|h5|msgpack)$/.test(p))) found.push("PyTorch / Checkpoint");
  return found.length > 0 ? found.join(", ") : "Unknown";
}

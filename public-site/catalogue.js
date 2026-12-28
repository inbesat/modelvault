"use strict";

// The list is only data: anything in it that isn't shaped like a published model is left out, and nothing in it
// reaches a command or a link before passing these.
const SAFE = {
  id: /^[A-Za-z0-9][A-Za-z0-9-]{0,99}$/,
  repo: /^[A-Za-z0-9_][\w.-]*(\/[\w.-]+)?$/,
  commit: /^[0-9a-f]{40}$/,
  sha: /^[0-9a-f]{64}$/,
  part: /^[A-Za-z0-9_-][A-Za-z0-9_.-]*$/,
  piece: /^(?![- .]+$)[^- ][\w.+()=,@ -]*(?<![. ])$/,
  source: /^https:\/\/[a-z0-9.-]+\/[\w./~-]*\/$/,
};

const isSize = (n) => Number.isSafeInteger(n) && n >= 0;
const isPath = (path) => typeof path === "string" && path.split("/").every((p) => /^[\w.+()=,@ -]+$/.test(p) && SAFE.piece.test(p));

function isFile(f) {
  return f && isPath(f.path) && isSize(f.size) && SAFE.sha.test(f.sha256) && Array.isArray(f.parts)
    && f.parts.every((p) => p && SAFE.part.test(p.name) && isSize(p.size) && SAFE.sha.test(p.sha256))
    && f.parts.reduce((sum, p) => sum + p.size, 0) === f.size;
}

function isModel(m) {
  return m && SAFE.id.test(m.id) && SAFE.repo.test(m.repo) && SAFE.commit.test(m.commit) && typeof m.license === "string"
    && Array.isArray(m.files) && m.files.length > 0 && m.files.every(isFile)
    && Array.isArray(m.sources) && m.sources.length > 0 && m.sources.every((s) => typeof s === "string" && SAFE.source.test(s));
}

const CATEGORIES = { chat: "Chat", coding: "Coding", vision: "Vision", image: "Image and video", audio: "Audio", embeddings: "Embeddings", other: "Other" };

// What the model is, as far as its publisher's own data said. Newer entries have it. Odd values are left out.
const ABOUT = {
  family: (v) => typeof v === "string" && /^[\w. -]{1,40}$/.test(v), architecture: (v) => typeof v === "string" && /^[\w.-]{1,80}$/.test(v),
  parameters: (v) => Number.isSafeInteger(v) && v > 0, context: (v) => Number.isSafeInteger(v) && v > 0,
  task: (v) => typeof v === "string" && /^[\w.-]{1,80}$/.test(v), base: (v) => typeof v === "string" && SAFE.repo.test(v),
  category: (v) => typeof v === "string" && Object.hasOwn(CATEGORIES, v), uncensored: (v) => v === true,
};

/** The words for what kind of model it is, such as "Chat" and "Uncensored". */
const kindOf = (m) => [CATEGORIES[m.about?.category], m.about?.uncensored && "Uncensored"].filter(Boolean);

function readAbout(about) {
  const given = about && typeof about === "object" ? about : {};
  return Object.fromEntries(Object.entries(ABOUT).filter(([name, fine]) => fine(given[name])).map(([name]) => [name, given[name]]));
}

function readList(doc) {
  if (!doc || doc.version !== 1 || !Array.isArray(doc.models)) throw new Error("The list of models can't be read.");
  return doc.models.filter(isModel).map((m) => ({ ...m, size: m.files.reduce((sum, f) => sum + f.size, 0),
    ...("about" in m ? { about: readAbout(m.about) } : {}) }));
}

function human(n) {
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (n < 1000) return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
    n /= 1000;
  }
  return `${n.toFixed(2)} TB`;
}

function matches(model, words) {
  const text = [model.repo, model.license, ...kindOf(model), ...model.files.map((f) => f.path)].join(" ").toLowerCase();
  return words.toLowerCase().split(/\s+/).every((w) => text.includes(w));
}

// ---------------------------------------------------------------- filters and order

const FORMATS = { gguf: "GGUF", safetensors: "Safetensors", onnx: "ONNX", bin: "PyTorch", pt: "PyTorch", pth: "PyTorch", ckpt: "PyTorch",
  h5: "TensorFlow", msgpack: "Flax", tflite: "TFLite" };
const QUANT = /(?:^|[-_.])((?:I?Q\d+(?:_[0-9A-Z]{1,3}){0,3})|TQ\d_\d|BF16|F16|F32)(?=[-_.]|$)/gi;
const HELPER = /(^|\/)(mtp|draft)[-_.][^/]*$|(^|[-_./])(lora|imatrix)([-_.]|$)|mmproj/i;      // GGUF files that go with a model and aren't one

const formatOf = (path) => FORMATS[path.split("/").pop().split(".").slice(1).pop()?.toLowerCase()];

/** What a GGUF file's name says about how far it was made smaller, such as Q4_K_M. */
function quantOf(path) {
  const name = path.split("/").pop();
  if (!/\.gguf$/i.test(name) || HELPER.test(path)) return null;
  const found = [...name.replace(/-\d{5}-of-\d{5}(?=\.)/, "").slice(0, -5).matchAll(QUANT)];
  return found.length > 0 ? found.at(-1)[1].toUpperCase() : null;
}

const different = (values) => [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b, "en", { numeric: true }));

function traits(m) {
  const main = m.files.filter((f) => formatOf(f.path) && !HELPER.test(f.path));
  return { format: different(m.files.map((f) => formatOf(f.path))), quant: different(m.files.map((f) => quantOf(f.path))),
    licence: [m.license], family: different([m.about?.family]), sizes: (main.length > 0 ? main : m.files).map((f) => f.size) };
}

const LIMITS = [1, 2, 4, 8, 16, 32, 64];      // GB for one model file, which about has to fit in memory

const ORDERS = {
  newest: ["Newest first", (a, b) => String(b.published || "").localeCompare(String(a.published || ""))],
  name: ["Name", (a, b) => a.repo.localeCompare(b.repo)],
  small: ["Smallest first", (a, b) => a.size - b.size],
  large: ["Largest first", (a, b) => b.size - a.size],
};

/** The filters that would really separate these models, with their choices. */
function usefulFilters(models) {
  const all = models.map(traits);
  const found = {};
  for (const name of ["family", "format", "quant", "licence"]) {
    const values = different(all.flatMap((t) => t[name]));
    if (values.some((v) => !all.every((t) => t[name].includes(v)))) found[name] = values;
  }
  const limits = LIMITS.filter((gb) => new Set(all.map((t) => t.sizes.some((s) => s <= gb * 1e9))).size === 2);
  if (limits.length > 0) found.upto = limits.map(String);
  return found;
}

/** The categories that have models, in a fixed order, as [key, name, how many]. */
function usedCategories(models) {
  return Object.entries(CATEGORIES).map(([key, name]) => [key, name, models.filter((m) => m.about?.category === key).length])
    .filter(([, , size]) => size > 0);
}

function choose(models, { words = "", order = "newest", upto, category, ...wanted }) {
  return models.filter((m) => {
    const t = traits(m);
    return (!words || matches(m, words)) && (!category || m.about?.category === category) && (!upto || t.sizes.some((s) => s <= Number(upto) * 1e9))
      && ["family", "format", "quant", "licence"].every((name) => !wanted[name] || t[name].includes(wanted[name]));
  }).sort((ORDERS[order] || ORDERS.newest)[1]);
}

// ---------------------------------------------------------------- the commands

const folderName = (model) => model.repo.replace("/", "_") + "_" + model.commit;
const partList = (f) => f.parts.map((p) => `'${p.name}:${p.sha256}'`);

// Both commands do the same: fetch each part, carry on with half-finished ones, check every hash, join and check again.
// First they delete joined files that an earlier run couldn't finish. No comments inside: pasted into zsh, they are errors.
function windowsCommand(model, files) {
  return `& {
  $ErrorActionPreference = 'Stop'
  $to = Join-Path $HOME 'Downloads\\${folderName(model)}'
  function Test-Hash($file, $sha) { (Test-Path -LiteralPath $file) -and ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -eq $sha) }
  if (Test-Path -LiteralPath $to) {
    Get-ChildItem -LiteralPath $to -File | Where-Object { $_.Name -match '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\\.joining$' } | Remove-Item -Force
  }
  function Get-Model($name, $sha, $parts) {
    $target = Join-Path $to $name
    if (Test-Hash $target $sha) { Write-Host "$name is already complete"; return }
    if (Test-Path -LiteralPath $target) { throw "Existing file differs: $target. Move it before retrying." }
    New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
    $pieces = @()
    foreach ($part in $parts) {
      $file, $hash = $part -split ':'
      $piece = Join-Path $to "$file.download"
      foreach ($from in ${model.sources.map((s) => `'${s}'`).join(", ")}) {
        if (Test-Hash $piece $hash) { break }
        Write-Host "Downloading $file"
        curl.exe -fL -C - --retry 5 -o $piece "$from$file"
      }
      if (-not (Test-Hash $piece $hash)) { throw "$file is incomplete. Run this again to continue. If that doesn't help, delete $piece first." }
      $pieces += $piece
    }
    $joined = Join-Path $to "$([guid]::NewGuid()).joining"
    try {
      $out = [IO.File]::Open($joined, [IO.FileMode]::CreateNew)
      try { foreach ($piece in $pieces) { $in = [IO.File]::OpenRead($piece); try { $in.CopyTo($out) } finally { $in.Close() } } } finally { $out.Close() }
      if (-not (Test-Hash $joined $sha)) { throw "$name didn't pass its check." }
      [IO.File]::Move($joined, $target)
    } finally { if (Test-Path -LiteralPath $joined) { Remove-Item -LiteralPath $joined -Force } }
    $pieces | ForEach-Object { Remove-Item -LiteralPath $_ }
    Write-Host "$name is complete and matches its checksum"
  }
${files.map((f) => `  Get-Model '${f.path}' '${f.sha256}' @(${partList(f).join(", ")})`).join("\n")}
  Write-Host "Saved in $to"
}`;
}

function unixCommand(model, files) {
  return `(
to="$HOME/Downloads/${folderName(model)}"; joined=
trap 'if [ -n "$joined" ]; then rm -f "$joined"; fi' EXIT
trap 'exit 1' HUP INT TERM
if [ -d "$to" ]; then find "$to" -maxdepth 1 -type f -name '.joining.????????' -exec rm -f {} +; fi
sum() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d ' ' -f 1; }
check() { [ -f "$1" ] && [ "$(sum "$1")" = "$2" ]; }
get() {
  name=$1; target="$to/$1"; sha=$2; shift 2
  if check "$target" "$sha"; then echo "$name is already complete"; return; fi
  mkdir -p "$(dirname "$target")" || exit 1
  if [ -e "$target" ] || [ -L "$target" ]; then echo "Existing file differs: $target. Move it before retrying."; exit 1; fi
  for part in "$@"; do
    file=\${part%%:*}; hash=\${part#*:}; piece="$to/$file.download"
    for from in ${model.sources.map((s) => `'${s}'`).join(" ")}; do
      if check "$piece" "$hash"; then break; fi
      echo "Downloading $file"
      curl -fL -C - --retry 5 -o "$piece" "$from$file"
    done
    check "$piece" "$hash" || { echo "$file is incomplete. Run this again to continue. If that doesn't help, delete $piece first."; exit 1; }
  done
  joined=$(mktemp "$to/.joining.XXXXXXXX") || exit 1
  for part in "$@"; do cat "$to/\${part%%:*}.download" >> "$joined" || exit 1; done
  check "$joined" "$sha" || { echo "$name didn't pass its check."; exit 1; }
  mv -n "$joined" "$target" && [ ! -e "$joined" ] || exit 1
  joined=
  for part in "$@"; do rm -f "$to/\${part%%:*}.download"; done
  echo "$name is complete and matches its checksum"
}
${files.map((f) => ["get", `'${f.path}'`, `'${f.sha256}'`, ...partList(f)].join(" ")).join("\n")}
echo "Saved in $to"
)`;
}

// ---------------------------------------------------------------- a checksum as a picture

/** The 256 bits of a SHA-256, in reading order. */
const bitsOf = (sha) => [...sha].flatMap((c) => [8, 4, 2, 1].map((bit) => (parseInt(c, 16) & bit ? 1 : 0)));

/** How many bytes one cube stands for, as a round number, so that a file of any size takes 256 to 1,400 cubes. */
function cubesFor(size) {
  let unit = 1;
  for (let i = 0; size / unit > 1400; i += 1) unit *= [2, 2.5, 2][i % 3];
  return { unit, cubes: Math.max(256, Math.ceil(size / unit)) };
}

/** One path with a square for every bit that is set. */
const patternPath = (sha) => bitsOf(sha).map((bit, i) => (bit ? `M${i % 16} ${Math.floor(i / 16)}h1v1h-1z` : "")).join("");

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

function readList(doc) {
  if (!doc || doc.version !== 1 || !Array.isArray(doc.models)) throw new Error("The list of models can't be read.");
  return doc.models.filter(isModel).map((m) => ({ ...m, size: m.files.reduce((sum, f) => sum + f.size, 0) }));
}

function human(n) {
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (n < 1000) return unit === "B" ? `${n} B` : `${n.toFixed(1)} ${unit}`;
    n /= 1000;
  }
  return `${n.toFixed(2)} TB`;
}

function matches(model, words) {
  const text = [model.repo, model.license, ...model.files.map((f) => f.path)].join(" ").toLowerCase();
  return words.toLowerCase().split(/\s+/).every((w) => text.includes(w));
}

const folderName = (model) => model.repo.replace("/", "_");
const partList = (f) => f.parts.map((p) => `'${p.name}:${p.sha256}'`);

// Both commands do the same: fetch each part, carry on with half-finished ones, check every hash, join and check again.
function windowsCommand(model, files) {
  return `& {
  $ErrorActionPreference = 'Stop'
  $to = Join-Path $HOME 'Downloads\\${folderName(model)}'
  function Test-Hash($file, $sha) { (Test-Path -LiteralPath $file) -and ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -eq $sha) }
  function Get-Model($name, $sha, $parts) {
    $target = Join-Path $to $name
    if (Test-Hash $target $sha) { Write-Host "$name is already complete"; return }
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
    $joined = "$target.joining"
    $out = [IO.File]::Create($joined)
    try { foreach ($piece in $pieces) { $in = [IO.File]::OpenRead($piece); try { $in.CopyTo($out) } finally { $in.Close() } } } finally { $out.Close() }
    if (-not (Test-Hash $joined $sha)) { throw "$name didn't pass its check." }
    Move-Item -Force -LiteralPath $joined -Destination $target
    $pieces | ForEach-Object { Remove-Item -LiteralPath $_ }
    Write-Host "$name is complete and matches its checksum"
  }
${files.map((f) => `  Get-Model '${f.path}' '${f.sha256}' @(${partList(f).join(", ")})`).join("\n")}
  Write-Host "Saved in $to"
}`;
}

function unixCommand(model, files) {
  return `(
to="$HOME/Downloads/${folderName(model)}"
sum() { if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d ' ' -f 1; }
check() { [ -f "$1" ] && [ "$(sum "$1")" = "$2" ]; }
get() {
  name=$1; target="$to/$1"; sha=$2; shift 2
  if check "$target" "$sha"; then echo "$name is already complete"; return; fi
  mkdir -p "$(dirname "$target")" || exit 1
  : > "$target.joining" || exit 1
  for part in "$@"; do
    file=\${part%%:*}; hash=\${part#*:}; piece="$to/$file.download"
    for from in ${model.sources.map((s) => `'${s}'`).join(" ")}; do
      if check "$piece" "$hash"; then break; fi
      echo "Downloading $file"
      curl -fL -C - --retry 5 -o "$piece" "$from$file"
    done
    check "$piece" "$hash" || { echo "$file is incomplete. Run this again to continue. If that doesn't help, delete $piece first."; exit 1; }
  done
  for part in "$@"; do cat "$to/\${part%%:*}.download" >> "$target.joining" || exit 1; done
  check "$target.joining" "$sha" || { echo "$name didn't pass its check."; exit 1; }
  mv -f "$target.joining" "$target" || exit 1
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

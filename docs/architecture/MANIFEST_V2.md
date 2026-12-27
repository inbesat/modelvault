# Manifest v2 specification

Status: contract for Phase 1. Manifest v1 remains readable/importable; new
completed archives write v2 documents. A v2 manifest is a private recovery
document and may contain Telegram storage bindings, so it is never copied into the
shared catalogue.

## 1. Goals

- Give every archive a durable UUID generated locally, independent of the local
  integer model number and independent of Supabase availability.
- Freeze a deterministic, hashable logical inventory: source revision, selected
  files, SHA-256 for every newly archived file, and the complete per-file part
  plan.
- Separate portable logical content from replaceable storage bindings so moving
  channels, repairing parts, or exporting to another drive does not change archive
  identity.
- Keep v1 manifests importable, validating their structure and never inventing
  missing hashes.

## 2. Document shape

A v2 manifest document has the logical fields below and one `storage` binding:

```json
{
  "manifest_version": 2,
  "archive_id": "9f1c2d3e-4a5b-4c6d-8e7f-0123456789ab",
  "inventory_sha256": "40b6e1a12d15266d68782a9e9e87e4008f10ce1ec62e0590a641dd3ae41a7973",
  "created_at": "2026-12-27T12:00:00+00:00",
  "source": {
    "provider": "huggingface",
    "repo": "owner/example",
    "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "license": "apache-2.0",
    "gated": false
  },
  "files": [
    {
      "path": "model.gguf",
      "size": 5,
      "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
      "git_sha1": null,
      "part_size": 4,
      "part_count": 2,
      "parts_sha256": "1baba72e087505e7e34ea011cd42f4171f5453651636c22867ebe9f679908dee",
      "parts": [
        {
          "idx": 0,
          "offset": 0,
          "size": 4,
          "sha256": "0ebdc3317b75839f643387d783535adc360ca01f33c75f7c1e7373adcd675c0b"
        },
        {
          "idx": 1,
          "offset": 4,
          "size": 1,
          "sha256": "65c74c15a686187bb6bbf9958f494fc6b80068034a659a9ad44991b08c58f2d2"
        }
      ]
    }
  ],
  "storage": {
    "kind": "telegram",
    "channel": -1001234567890,
    "binding_revision": 1,
    "supersedes_manifest_sha256": null,
    "part_messages": [
      {"path": "model.gguf", "idx": 0, "message_id": 101},
      {"path": "model.gguf", "idx": 1, "message_id": 102}
    ]
  }
}
```

### Field rules

- `manifest_version`: integer `2`.
- `archive_id`: lowercase hyphenated UUID string. Generated locally when the
  archive identity is first assigned (UUID v4 is sufficient; UUIDv7 is permitted
  if an implementation wants time ordering). Never the local integer model ID.
- `inventory_sha256`: 64 lowercase hex characters computed as specified in
  Section 3.
- `created_at`: RFC 3339 UTC timestamp with offset; for one archive identity this
  is the archive's creation timestamp and does not change when a binding is
  reissued. The application's existing `datetime.now(timezone.utc).isoformat(
  timespec="seconds")` form (`+00:00`) is valid.
- `source.provider`: `"huggingface"` in v1 of the foundation.
- `source.repo`: provider canonical `owner/name` string (untrusted display text,
  validated against the existing Hugging Face link rules).
- `source.revision`: 40 lowercase hex commit SHA.
- `source.license`: raw license string or `null`.
- `source.gated`: boolean.
- `files`: non-empty array, sorted by `path` (Unicode code point order, which is
  Python's string sort). No duplicate `path` and no two entries whose
  Windows-normalized `path_key` collide.
- File fields:
  - `path`: exact POSIX-style relative path from the source repository; non-empty,
    no absolute path, no backslash, no `.`/`..` segments, no control characters,
    no Windows reserved device names or trailing dot/space per segment.
  - `size`: non-negative integer byte count.
  - `sha256`: 64 lowercase hex characters for a v2 manifest. New archives compute
    it for every file, including small non-LFS files that Hugging Face does not
    list with an LFS SHA-256. Empty files use SHA-256 of the empty byte string.
  - `git_sha1`: 40 lowercase hex git blob SHA-1 when known, otherwise `null`.
  - `part_size`: positive integer bytes per part (`PART_SIZE` in the app).
  - `part_count`: non-negative integer; equals `len(parts)` and equals
    `ceil(size / part_size)` (zero for an empty file).
  - `parts`: ordered by `idx`, `0..part_count-1`. Each part has `idx`, `offset`,
    `size`, `sha256` (64 lowercase hex). Offsets are contiguous from zero and
    part sizes sum to file `size`; every non-final part has size `part_size` and
    the final part has size `1..part_size`. Empty files have `parts: []`.
  - `parts_sha256`: SHA-256 of the canonical JSON of the array of part objects
    `{idx, offset, size, sha256}` in ascending `idx` order, using the canonical
    serializer in Section 3. The empty array hashes to
    `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`; readers
    must compute it rather than hardcode it.
- `storage`: present in a complete manifest/export binding; it is **not** part of
  `inventory_sha256`.
  - `kind`: `"telegram"` in v1 of the foundation.
  - `channel`: signed Telegram peer ID integer (private locator; never shared).
  - `binding_revision`: integer `>= 1`, starts at 1 for an archive and increments
    by one whenever part messages or the storage location are reissued.
  - `supersedes_manifest_sha256`: `null` for binding revision 1; for later
    revisions, the `manifest_sha256` of the previous full v2 manifest document.
  - `part_messages`: array sorted by `(path, idx)` with one entry for every part
    in `files`: `{"path": string, "idx": int, "message_id": positive int}`. No
    missing/extra/duplicate entries. Empty files contribute no entries.
- **Compatibility `repo` alias:** locally generated and exported v2 manifests also
  carry a top-level `"repo": "<source.repo>"` string so v1-era readers and existing
  export consumers keep working. It is redundant display metadata, not part of the
  logical inventory or manifest hash: `inventory_sha256` ignores it, and
  `manifest_sha256` is computed over the canonical document with this top-level
  `repo` key removed. A manifest without the alias hashes identically (the fixture
  above has no alias and keeps the published hashes). On read, if present it must
  equal `source.repo`; it is private/local manifest metadata and is never copied to
  the shared catalogue or outbox.
- The manifest does not contain its own Telegram message ID; message IDs cannot
  reference the bytes that produce them. The local database
  (`models.manifest_message`, `archive_storage_bindings.manifest_message_id`,
  nullable for imported v2 manifests where the message ID is not yet known) records
  the message ID after upload. `manifest_sha256` is the SHA-256 of the canonical
  JSON of the complete manifest document including `storage` and excluding the
  optional top-level `repo` compatibility alias; it is stored in the local binding
  row and used by the next `supersedes` pointer.

### Example hashes

For the fixture above:

| Value | Hash |
|---|---|
| `parts_sha256` | `1baba72e087505e7e34ea011cd42f4171f5453651636c22867ebe9f679908dee` |
| `inventory_sha256` | `40b6e1a12d15266d68782a9e9e87e4008f10ce1ec62e0590a641dd3ae41a7973` |
| full manifest `manifest_sha256` | `7f88feb0b9816a321aa20d516ce654c4f1af7fa72be6cc229fbc75d62e5c7d9e` |

These values are asserted by Phase 1 tests.

## 3. Canonical JSON and inventory hash

Canonicalization is intentionally narrow and deterministic:

- Input is JSON with objects, arrays, strings, integers, booleans, and null only.
  No floating-point numbers; reject NaN/Infinity.
- Serialize with Python's:
  `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
  allow_nan=False)` encoded as UTF-8 without a BOM.
- Object keys are sorted by Unicode code point (Python `sort_keys=True`).
- No insignificant whitespace. Strings use standard JSON escaping for quotes,
  backslash, and control characters; non-ASCII characters are written directly as
  UTF-8. `/` is not escaped. Numbers are base-10 integers without leading plus or
  zeros.
- The on-disk/Telegram manifest may be rendered with indentation for readability,
  but all hashes are computed from the canonical bytes of the in-memory document
  (or, for `inventory_sha256`, the logical content described below).

### `parts_sha256`

```text
canonical_bytes = canon_json([{idx, offset, size, sha256}, ... in idx order])
parts_sha256 = hex(SHA256(canonical_bytes))
```

### `inventory_sha256`

Build the logical object with exactly these keys and values:

```json
{
  "archive_id": "...",
  "created_at": "...",
  "files": ["file objects with path,size,sha256,git_sha1,part_size,part_count,parts_sha256,parts in sorted order"],
  "manifest_version": 2,
  "source": {"provider": "huggingface", "repo": "...", "revision": "...", "license": null, "gated": false}
}
```

Deliberately exclude `inventory_sha256` itself (it is the hash of this object),
`storage` (bindings are private and replaceable), the optional top-level `repo`
compatibility alias, and any local numeric model ID. Then:

```text
inventory_sha256 = hex(SHA256(canon_json(logical_object)))
```

The manifest's `files` array is sorted by `path`; each file's `parts` array is
sorted by `idx`. Readers recompute `inventory_sha256` from the manifest's logical
fields and compare it with the stored value and with the local snapshot.

### `manifest_sha256`

```text
manifest_sha256 = hex(SHA256(canon_json(manifest_document without top-level repo alias)))
```

The `storage` binding is included; the optional top-level `repo` compatibility
alias is omitted. Existing hashes are unchanged when the alias is added or absent.

## 4. Binding revisions and repair

- Starting an archive creates a local draft snapshot with its archive UUID,
  planned counts, and `state='incomplete'`. Completion computes any missing file
  SHA-256 honestly from freshly uploaded data, read-back Telegram part bytes, or
  the empty-string hash for an empty file (failing clearly if it cannot be
  established), seals the snapshot/inventory, posts the v2 manifest, and then
  records the binding row with the local manifest message ID, sets state `stored`,
  clears the verification cache, and enqueues `archive.record`.
- Initial completion creates `binding_revision = 1`,
  `supersedes_manifest_sha256 = null`.
- Repair changes only part message bindings (and potentially the channel if a
  future explicit migration exists). It keeps `archive_id`, `inventory_sha256`,
  `created_at`, source, files, and part-content hashes unchanged. It uploads the
  replacement parts, writes a new manifest with
  `binding_revision = previous + 1`,
  `supersedes_manifest_sha256 = previous manifest_sha256`, and the new
  `part_messages`. The old manifest message remains in the channel; the new one is
  discoverable by `archive_id` + highest `binding_revision`. Locally, the newest
  binding row is recorded and the `/manifests` cache file for that `archive_id`
  holds the newest binding.
- A binding revision update never changes the logical archive or its shared
  identity. The shared database stores no `storage` object.
- A complete Drive export manifest includes the same logical content and current
  Telegram `storage` binding so it can restore from Telegram; the drive copy's own
  location is intentionally not inside the manifest (the file's folder is the
  copy location).

## 5. Naming and local storage

- Local/Telegram filename:
  `<sanitized_repo>-<archive_id>.modelvault.json`, using the existing safe
  filename normalization for `repo` (non-word/dot/dash characters become `_`).
  `archive_id` is lowercase UUID text. Examples:
  `owner_tiny-9f1c2d3e-4a5b-4c6d-8e7f-0123456789ab.modelvault.json`.
- The local cache path is `$MODELVAULT_HOME/manifests/<filename>`. A later
  binding revision for the same archive overwrites the local cache file but
  leaves prior Telegram messages untouched. Different archive snapshots of the
  same repo/revision have different `archive_id` names, so they never overwrite
  each other.
- A legacy v1 snapshot (`manifest_version=1`) keeps the legacy
  `<sanitized_repo>-<commit8>.modelvault.json` filename when exported or when a
  repair reissues its v1 manifest; new archives always use the archive UUID name.
- Telegram caption should include `MANIFEST`, the repo/revision label, and the
  archive UUID so a user can find a manifest; it is not part of the hash.
- v1 local filenames remain readable through `import`.

## 6. v1 compatibility and validation

V1 documents remain recognizable by `"modelvault": 1` and keep their existing
shape (`repo`, `commit`, `license`, `channel`, `created`, `files` with
`sha256` possibly `null` for non-LFS small files and `parts` with `message_id`).
The v2 reader accepts v1 imports with these rules:

- Require object shape, `modelvault == 1`, `repo`/`commit`/`created`/`channel`
  types, 40-hex commit, non-empty `files`, safe unique paths (including Windows
  collision checks), valid hashes where non-null, `part_size > 0`, contiguous
  exact part coverage per file, 64-hex part hashes, positive integer message IDs,
  and `sha256` or `git_sha1` present for every file.
- Never fabricate a missing file SHA-256. Store `sha256 = null` and record the
  local snapshot as legacy `manifest_version = 1`.
- Treat `channel`/`message_id` as this device's local Telegram binding. Assign a
  local archive UUID (as a v1 snapshot identity for local tracking) but do not
  claim a v2 `inventory_sha256` over invented hashes: legacy snapshots store
  `manifest_version=1`, `inventory_sha256=NULL`, and `manifest_sha256=NULL`.
  New code never posts a v1-shaped manifest for a new v2 archive.
- Duplicate v1 import keeps the legacy rejection behavior: an existing
  `(repo, commit, channel)` archive means "already in the catalogue".
- V2 import validates everything above plus `manifest_version == 2`,
  `archive_id` UUID, `inventory_sha256` recomputation, `parts_sha256`
  recomputation, optional top-level `repo` alias equality if present,
  `storage.kind == "telegram"`, `binding_revision >= 1`,
  `supersedes_manifest_sha256` null when revision 1 / valid hex when later, and
  exact `part_messages` coverage. If `archive_id` already exists locally:
  - the exact same manifest (same logical inventory and same storage
    binding/parts) is rejected with the existing duplicate error (matching CLI
    expectations);
  - the same `archive_id` with a different logical inventory/manifest hash or a
    different storage binding (including a different `binding_revision` or
    `part_messages`) is rejected as a conflicting manifest. Phase 1 `import`
    never silently accepts or updates a different binding revision for an
    existing archive; explicit binding update belongs to a later convergence
    step.
  A valid new v2 import writes a local model row, files/parts, snapshot
  (`manifest_version=2`, state `stored`), snapshot files, a storage binding row
  with `manifest_message_id=NULL`, an imported history event, and one
  `archive.record` outbox row.
- Export writes the current v2 logical+storage manifest with the top-level `repo`
  alias for a v2 snapshot; a legacy v1 snapshot exports a v1 manifest.
- Untrusted manifests: never execute content, never trust paths, and validate all
  sizes/counts before inserting. Reject oversized or malformed JSON with a clean
  `VaultError`, not a traceback.

## 7. Legacy archive caveat

Existing v1 archives (including the owner's real archive #1) may lack file-level
SHA-256 for small non-LFS files. Migration 1 backfills them as legacy v1
snapshots (`manifest_version=1`, `inventory_sha256=NULL`) without touching their
stored bytes or inventing hashes. V1 manifests imported in Phase 1 remain legacy
v1 snapshots; no v2 inventory hash is claimed. New archives always write v2 and
compute real per-file SHA-256 values during upload/completion. Phase 1 does not
modify or verify archive #1 as part of development.

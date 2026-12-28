"""Phase 1 manifest v2: hashing, validation, v1 compatibility, import and export."""
import copy
import gc
import json
import uuid

import pytest

import modelvault as mv
import mv_catalogue as mc
from catalogue_helpers import (
    EMPTY_PARTS, FIXTURE_DOC, FIXTURE_INVENTORY_SHA, FIXTURE_MANIFEST_SHA,
    FIXTURE_PARTS_SHA, add_tg_message, git_sha1, sha256_hex,
)

TS1 = "2026-12-01T00:00:00+00:00"
CHANNEL = -1001


def valid_v1_doc():
    return {
        "modelvault": 1,
        "repo": "owner/legacy",
        "commit": "d" * 40,
        "license": "mit",
        "channel": CHANNEL,
        "created": TS1,
        "files": [
            {
                "path": "small.txt",
                "size": 5,
                "sha256": None,
                "git_sha1": git_sha1(b"hello"),
                "part_size": 4,
                "parts": [
                    {"idx": 0, "offset": 0, "size": 4, "sha256": sha256_hex(b"hell"),
                     "message_id": 101},
                    {"idx": 1, "offset": 4, "size": 1, "sha256": sha256_hex(b"o"),
                     "message_id": 102},
                ],
            },
            {
                "path": "empty.txt",
                "size": 0,
                "sha256": sha256_hex(b""),
                "git_sha1": git_sha1(b""),
                "part_size": 4,
                "parts": [],
            },
        ],
    }


@pytest.mark.parametrize("bad", [None, [], "text", 7, {"nothing": 1}])
def test_validate_manifest_rejects_non_manifests(bad):
    with pytest.raises(mv.VaultError):
        mc.validate_manifest(bad)


def test_published_v2_fixture_hashes_and_alias_invariance():
    info = mc.validate_manifest_v2(copy.deepcopy(FIXTURE_DOC))
    assert info["manifest_version"] == 2
    assert info["files"][0]["parts_sha256"] == FIXTURE_PARTS_SHA
    assert info["inventory_sha256"] == FIXTURE_INVENTORY_SHA
    assert info["manifest_sha256"] == FIXTURE_MANIFEST_SHA
    assert info["archive_id"] == FIXTURE_DOC["archive_id"]
    assert info["storage"]["channel"] == -1001234567890
    assert info["storage"]["binding_revision"] == 1
    assert mc.parts_digest([]) == EMPTY_PARTS
    assert mc.EMPTY_FILE_SHA256 == sha256_hex(b"")

    with_alias = copy.deepcopy(FIXTURE_DOC)
    with_alias["repo"] = "owner/example"
    aliased = mc.validate_manifest_v2(with_alias)
    assert aliased["manifest_sha256"] == FIXTURE_MANIFEST_SHA
    assert aliased["inventory_sha256"] == FIXTURE_INVENTORY_SHA
    assert mc.manifest_sha256_of(with_alias) == FIXTURE_MANIFEST_SHA
    assert mc.canonical_sha256({k: v for k, v in with_alias.items() if k != "repo"}) == \
        FIXTURE_MANIFEST_SHA
    assert mc.validate_manifest(copy.deepcopy(with_alias))["manifest_sha256"] == \
        FIXTURE_MANIFEST_SHA

    built = mc.build_v2_manifest(
        FIXTURE_DOC["archive_id"], FIXTURE_DOC["created_at"], FIXTURE_DOC["source"],
        FIXTURE_DOC["files"], FIXTURE_DOC["storage"], repo_alias=False)
    assert built == FIXTURE_DOC
    built_alias = mc.build_v2_manifest(
        FIXTURE_DOC["archive_id"], FIXTURE_DOC["created_at"], FIXTURE_DOC["source"],
        FIXTURE_DOC["files"], FIXTURE_DOC["storage"])
    assert built_alias["repo"] == "owner/example"
    assert mc.manifest_sha256_of(built_alias) == FIXTURE_MANIFEST_SHA


def test_canonical_json_is_compact_sorted_utf8_and_rejects_non_finite():
    value = {"z": 1, "a": "Caf\u00e9", "list": [True, None, 0]}
    raw = mc.canonical_bytes(value)
    assert raw == '{"a":"Caf\u00e9","list":[true,null,0],"z":1}'.encode("utf-8")
    assert mc.canonical_sha256(value) == sha256_hex(raw)
    with pytest.raises(ValueError):
        mc.canonical_bytes({"float": float("nan")})


def v1_invalid_cases():
    cases = []

    def add(name, change):
        doc = valid_v1_doc()
        change(doc)
        cases.append(pytest.param(doc, id=name))

    add("missing-version", lambda d: d.pop("modelvault"))
    add("wrong-version", lambda d: d.update(modelvault=2))
    add("extra-top-key", lambda d: d.update(extra=1))
    add("reserved-repo", lambda d: d.update(repo="datasets/x"))
    add("repo-with-space", lambda d: d.update(repo="owner/bad repo"))
    add("commit-uppercase", lambda d: d.update(commit="D" * 40))
    add("license-not-text", lambda d: d.update(license=5))
    add("channel-bool", lambda d: d.update(channel=True))
    add("created-non-utc", lambda d: d.update(created="2026-12-01T00:00:00+02:00"))
    add("empty-files", lambda d: d.update(files=[]))
    add("no-known-file-hash", lambda d: d["files"][0].update(sha256=None, git_sha1=None))
    add("uppercase-file-sha256", lambda d: d["files"][1].update(sha256="A" * 64))
    add("bad-git-sha1", lambda d: d["files"][0].update(git_sha1="xyz"))
    add("extra-file-key", lambda d: d["files"][0].update(extra=1))
    add("zero-part-size", lambda d: d["files"][0].update(part_size=0))
    add("missing-part", lambda d: d["files"][0]["parts"].pop())
    add("parts-out-of-order", lambda d: d["files"][0]["parts"].reverse())
    add("part-offset-gap", lambda d: d["files"][0]["parts"][1].update(offset=5))
    add("uppercase-part-sha", lambda d: d["files"][0]["parts"][0].update(sha256="A" * 64))
    add("zero-message-id", lambda d: d["files"][0]["parts"][0].update(message_id=0))
    add("bool-message-id", lambda d: d["files"][0]["parts"][0].update(message_id=True))
    add("absolute-path", lambda d: d["files"][0].update(path="/etc/passwd"))
    add("backslash-path", lambda d: d["files"][0].update(path="dir\\file.txt"))
    add("dotdot-path", lambda d: d["files"][0].update(path="a/../b.txt"))
    add("reserved-device-path", lambda d: d["files"][0].update(path="CON"))
    add("nested-reserved-device", lambda d: d["files"][0].update(path="dir/LPT1.txt"))
    add("trailing-dot-path", lambda d: d["files"][0].update(path="name."))
    add("colon-path", lambda d: d["files"][0].update(path="a:b"))
    add("control-char-path", lambda d: d["files"][0].update(path="a\x01b"))
    add("windows-path-collision",
        lambda d: d["files"].append({**copy.deepcopy(d["files"][0]), "path": "SMALL.TXT"}))
    return cases


@pytest.mark.parametrize("doc", v1_invalid_cases())
def test_v1_manifest_validation_rejects_bad_documents(doc):
    with pytest.raises(mv.VaultError) as caught:
        mc.validate_manifest(doc)
    assert "Traceback" not in str(caught.value)


def v2_invalid_cases():
    cases = []

    def add(name, change):
        doc = copy.deepcopy(FIXTURE_DOC)
        change(doc)
        cases.append(pytest.param(doc, id=name))

    add("missing-version", lambda d: d.pop("manifest_version"))
    add("wrong-version", lambda d: d.update(manifest_version=1))
    add("extra-top-key", lambda d: d.update(extra=1))
    add("missing-storage", lambda d: d.pop("storage"))
    add("wrong-inventory", lambda d: d.update(inventory_sha256="0" * 64))
    add("uppercase-archive-id", lambda d: d.update(archive_id=d["archive_id"].upper()))
    add("bad-archive-id", lambda d: d.update(archive_id="not-a-uuid"))
    add("non-utc-created", lambda d: d.update(created_at="2026-12-27T12:00:00+02:00"))
    add("bad-provider", lambda d: d["source"].update(provider="gitlab"))
    add("repo-alias-mismatch", lambda d: d.update(repo="owner/other"))
    add("repo-alias-not-text", lambda d: d.update(repo=123))
    add("gated-not-bool", lambda d: d["source"].update(gated=0))
    add("license-not-text", lambda d: d["source"].update(license=123))
    add("uppercase-revision", lambda d: d["source"].update(revision="A" * 40))
    add("no-files", lambda d: d.update(files=[]))
    add("missing-file-sha", lambda d: d["files"][0].update(sha256=None))
    add("missing-parts-sha", lambda d: d["files"][0].update(parts_sha256=None))
    add("wrong-parts-sha", lambda d: d["files"][0].update(parts_sha256="0" * 64))
    add("wrong-part-count", lambda d: d["files"][0].update(part_count=3))
    add("extra-file-key", lambda d: d["files"][0].update(message_id=101))
    add("missing-part", lambda d: d["files"][0]["parts"].pop())
    add("part-offset-wrong", lambda d: d["files"][0]["parts"][0].update(offset=1))
    add("parts-out-of-order", lambda d: d["files"][0]["parts"].reverse())
    add("file-path-backslash", lambda d: d["files"][0].update(path="dir\\model.gguf"))
    add("unsorted-files",
        lambda d: d["files"].append({**copy.deepcopy(d["files"][0]), "path": "aaa.gguf"}))
    add("windows-path-collision",
        lambda d: d["files"].insert(0, {**copy.deepcopy(d["files"][0]), "path": "Model.gguf"}))
    add("bad-storage-kind", lambda d: d["storage"].update(kind="drive"))
    add("zero-binding-revision", lambda d: d["storage"].update(binding_revision=0))
    add("revision-1-supersedes",
        lambda d: d["storage"].update(supersedes_manifest_sha256="a" * 64))
    add("revision-2-no-supersedes",
        lambda d: d["storage"].update(binding_revision=2))
    add("revision-2-bad-supersedes",
        lambda d: d["storage"].update(binding_revision=2, supersedes_manifest_sha256="xyz"))
    add("extra-storage-key", lambda d: d["storage"].update(drive="x"))
    add("channel-bool", lambda d: d["storage"].update(channel=True))
    add("missing-part-message", lambda d: d["storage"]["part_messages"].pop())
    add("extra-part-message",
        lambda d: d["storage"]["part_messages"].append(dict(d["storage"]["part_messages"][0])))
    add("part-messages-reordered", lambda d: d["storage"]["part_messages"].reverse())
    add("zero-part-message-id",
        lambda d: d["storage"]["part_messages"][0].update(message_id=0))
    add("bad-part-message-key",
        lambda d: d["storage"]["part_messages"][0].pop("message_id"))
    add("grammar-bad-sha256-shape", lambda d: d["files"][0].update(parts_sha256="0" * 63))
    add("bad-git-sha1", lambda d: d["files"][0].update(git_sha1="XYZ"))
    return cases


@pytest.mark.parametrize("doc", v2_invalid_cases())
def test_v2_manifest_validation_rejects_bad_documents(doc):
    with pytest.raises(mv.VaultError) as caught:
        mc.validate_manifest(doc)
    assert "Traceback" not in str(caught.value)


def test_parse_manifest_bytes_rejects_unsafe_json_and_oversize(monkeypatch):
    for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}', b"\xff\xfe",
                b"{not json", b"null"):
        with pytest.raises(mv.VaultError):
            mc.parse_manifest_bytes(raw)
    parsed = mc.parse_manifest_bytes('{"path":"Caf\u00e9/\u6a21\u578b.gguf"}'.encode("utf-8"))
    assert parsed == {"path": "Caf\u00e9/\u6a21\u578b.gguf"}
    monkeypatch.setattr(mc, "MAX_MANIFEST_BYTES", 10)
    with pytest.raises(mv.VaultError, match="too large"):
        mc.parse_manifest_bytes(b" " * 11)


def test_import_clean_errors_for_malformed_and_oversized_manifests(vault, tmp_path, monkeypatch, capsys):
    junk = tmp_path / "bad.json"
    junk.write_text('{"modelvault": 1, "repo": }', "utf-8")
    assert vault.run("import", junk) == 1
    err = capsys.readouterr().err
    assert "isn't a ModelVault manifest" in err and "Traceback" not in err

    dupe = tmp_path / "dupe.json"
    dupe.write_text('{"a": 1, "a": 2}', "utf-8")
    assert vault.run("import", dupe) == 1
    assert "isn't a ModelVault manifest" in capsys.readouterr().err

    oversized = tmp_path / "big.json"
    oversized.write_text(json.dumps(valid_v1_doc()), "utf-8")
    monkeypatch.setattr(mc, "MAX_MANIFEST_BYTES", 10)
    assert vault.run("import", oversized) == 1
    err = capsys.readouterr().err
    assert "too large" in err and "Traceback" not in err
    db = mv.open_db()
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    db.close()


def legacy_v1_fixture():
    data = b"legacy bytes"
    chunk_size = 4
    parts = []
    for idx, offset in enumerate(range(0, len(data), chunk_size)):
        chunk = data[offset:offset + chunk_size]
        parts.append({"idx": idx, "offset": offset, "size": len(chunk),
                      "sha256": sha256_hex(chunk), "message_id": 701 + idx})
    doc = {
        "modelvault": 1,
        "repo": "legacy/model",
        "commit": "d" * 40,
        "license": "mit",
        "channel": CHANNEL,
        "created": TS1,
        "files": [{
            "path": "legacy.txt",
            "size": len(data),
            "sha256": None,
            "git_sha1": git_sha1(data),
            "part_size": chunk_size,
            "parts": parts,
        }],
    }
    return doc, data, parts


def test_v1_import_is_legacy_no_outbox_and_exports_v1_manifest(vault, tmp_path, capsys):
    doc, data, parts = legacy_v1_fixture()
    source = tmp_path / "legacy.modelvault.json"
    source.write_text(json.dumps(doc, indent=1), "utf-8")
    assert vault.run("import", source) == 0
    out = capsys.readouterr().out
    assert "Added legacy/model as number 1." in out

    db = mv.open_db()
    snap = dict(mc.snapshot_for_model(db, 1))
    assert uuid.UUID(snap["archive_id"]).version == 4
    assert snap["manifest_version"] == 1
    assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
    assert snap["gated"] is None and snap["state"] == "stored"
    assert snap["file_count"] == 1 and snap["part_count"] == 3 and snap["total_bytes"] == len(data)
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    [sf] = mc.snapshot_files(db, snap["archive_id"])
    assert sf["sha256"] is None and sf["git_sha1"] == git_sha1(data)
    assert sf["part_count"] == 3
    assert sf["parts_sha256"] == mc.parts_digest(parts)
    model = db.execute("SELECT * FROM models WHERE id=1").fetchone()
    assert model["manifest_message"] is None and model["status"] == "stored"
    assert mv.manifest_name(db, model) == "legacy_model-dddddddd.modelvault.json"
    assert mv.make_manifest(db, model) == doc
    db.close()

    # Duplicate v1 imports keep the legacy rejection, with no extra rows.
    assert vault.run("import", source) == 1
    assert "already in the catalogue" in capsys.readouterr().err
    db = mv.open_db()
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    db.close()

    # Seed the fake channel with the archived part messages, then export a v1 fallback.
    for part in parts:
        chunk = data[part["offset"]:part["offset"] + part["size"]]
        add_tg_message(vault.tg, part["message_id"], "legacy.txt", chunk)
    drive = tmp_path / "drive"
    drive.mkdir()
    assert vault.run("export", 1, drive) == 0
    folder = drive / "legacy_model"
    assert (folder / "legacy.txt").read_bytes() == data
    manifest = folder / "legacy_model-dddddddd.modelvault.json"
    assert json.loads(manifest.read_text("utf-8")) == doc
    db = mv.open_db()
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 0
    [copy_row] = db.execute("SELECT * FROM copies").fetchall()
    assert (copy_row["kind"], copy_row["status"]) == ("drive", "ready")
    db.close()


def model_file_rows(db, model_id=1):
    return [dict(r) for r in db.execute(
        "SELECT path, size, sha256, git_sha1, part_size FROM files "
        "WHERE model_id=? ORDER BY path", (model_id,)).fetchall()]


def model_part_rows(db, model_id=1):
    return [dict(r) for r in db.execute(
        "SELECT f.path, p.idx, p.offset, p.size, p.sha256, p.message_id "
        "FROM parts p JOIN files f ON f.id=p.file_id WHERE f.model_id=? "
        "ORDER BY f.path, p.idx", (model_id,)).fetchall()]


def test_v2_export_import_roundtrip_and_conflicts(archived, tmp_path, capsys):
    drive = tmp_path / "drive"
    drive.mkdir()
    assert archived.run("export", 1, drive) == 0
    folder = drive / "owner_tiny"
    [manifest_path] = folder.glob("*.modelvault.json")
    exported_doc = json.loads(manifest_path.read_text("utf-8"))

    db = mv.open_db()
    orig_snap = dict(mc.snapshot_for_model(db, 1))
    orig_binding = dict(mc.latest_binding(db, orig_snap["archive_id"]))
    orig_model = dict(db.execute("SELECT * FROM models WHERE id=1").fetchone())
    [orig_outbox] = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox WHERE entity_kind='archive' AND operation='record'").fetchall()]
    orig_files = model_file_rows(db)
    orig_parts = model_part_rows(db)
    db.close()

    assert manifest_path.name == f"owner_tiny-{orig_snap['archive_id']}.modelvault.json"
    assert exported_doc["repo"] == "owner/tiny"
    exported = mc.validate_manifest(exported_doc)
    assert exported["archive_id"] == orig_snap["archive_id"]
    assert exported["inventory_sha256"] == orig_snap["inventory_sha256"]
    assert exported["manifest_sha256"] == orig_binding["manifest_sha256"]
    assert exported["storage"]["binding_revision"] == 1
    assert exported["storage"]["channel"] == CHANNEL
    assert exported["storage"]["supersedes_manifest_sha256"] is None
    assert {p.name for p in folder.iterdir()} == {*archived.files, manifest_path.name}
    for path, data in archived.files.items():
        assert (folder / path).read_bytes() == data

    # Lose the whole catalogue, then rebuild from the exported private manifest.
    gc.collect()
    mv.DB_FILE.unlink()
    assert archived.run("import", manifest_path) == 0
    assert "Added owner/tiny as number 1." in capsys.readouterr().out

    db = mv.open_db()
    snap = dict(mc.snapshot_for_model(db, 1))
    binding = dict(mc.latest_binding(db, snap["archive_id"]))
    model = dict(db.execute("SELECT * FROM models WHERE id=1").fetchone())
    assert snap["archive_id"] == orig_snap["archive_id"]
    assert snap["manifest_version"] == 2
    assert snap["manifest_sha256"] == orig_snap["manifest_sha256"] == orig_binding["manifest_sha256"]
    assert snap["inventory_sha256"] == orig_snap["inventory_sha256"]
    assert snap["state"] == "stored" and snap["last_verified_at"] is None
    assert (snap["file_count"], snap["part_count"], snap["total_bytes"]) == \
        (orig_snap["file_count"], orig_snap["part_count"], orig_snap["total_bytes"])
    assert snap["created_at"] == orig_snap["created_at"] and snap["gated"] == 0
    assert binding["binding_revision"] == 1
    assert binding["channel"] == CHANNEL and binding["manifest_message_id"] is None
    assert binding["manifest_sha256"] == orig_binding["manifest_sha256"]
    assert binding["supersedes_manifest_sha256"] is None
    assert model["repo"] == "owner/tiny" and model["commit_id"] == "c" * 40
    assert model["channel"] == CHANNEL and model["license"] == "apache-2.0"
    assert model["created"] == orig_model["created"]
    assert model["status"] == "stored" and model["verified_at"] is None
    assert model["manifest_message"] is None
    assert model_file_rows(db) == orig_files
    assert model_part_rows(db) == orig_parts
    [outbox] = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox WHERE entity_kind='archive' AND operation='record'").fetchall()]
    assert outbox["idempotency_key"] == f"archive.record:{orig_snap['archive_id']}"
    assert outbox["payload"] == orig_outbox["payload"]
    assert outbox["payload_sha256"] == orig_outbox["payload_sha256"]
    assert outbox["state"] == "pending" and outbox["attempts"] == 0
    events = [r["kind"] for r in db.execute("SELECT kind FROM events ORDER BY id").fetchall()]
    assert events == ["imported"]
    [loaded_model] = db.execute("SELECT * FROM models WHERE id=1").fetchall()
    assert mv.make_manifest(db, loaded_model) == exported_doc
    assert mv.manifest_name(db, loaded_model) == manifest_path.name
    db.close()

    # Exact duplicate is rejected and changes nothing.
    for _ in range(2):
        assert archived.run("import", manifest_path) == 1
        assert "already in the catalogue" in capsys.readouterr().err
    db = mv.open_db()
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM archive_snapshots").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    assert dict(mc.snapshot_for_model(db, 1)) == snap
    assert dict(mc.latest_binding(db, snap["archive_id"])) == binding
    db.close()

    # Same archive id + a different binding revision is a conflict, never an update.
    storage2 = {**exported_doc["storage"], "binding_revision": 2,
                "supersedes_manifest_sha256": orig_binding["manifest_sha256"]}
    conflict_binding = mc.build_v2_manifest(
        exported_doc["archive_id"], exported_doc["created_at"], exported_doc["source"],
        exported_doc["files"], storage2)
    info2 = mc.validate_manifest_v2(conflict_binding)
    assert info2["inventory_sha256"] == orig_snap["inventory_sha256"]
    assert info2["manifest_sha256"] != orig_binding["manifest_sha256"]
    conflict_path = tmp_path / "conflict-binding.modelvault.json"
    conflict_path.write_text(json.dumps(conflict_binding, indent=1), "utf-8")
    assert archived.run("import", conflict_path) == 1
    assert "conflicts with an archive" in capsys.readouterr().err

    # Same archive id + changed logical content (new license) is also a conflict.
    conflict_logical = mc.build_v2_manifest(
        exported_doc["archive_id"], exported_doc["created_at"],
        {**exported_doc["source"], "license": "mit"},
        exported_doc["files"], exported_doc["storage"])
    logical_info = mc.validate_manifest_v2(conflict_logical)
    assert logical_info["inventory_sha256"] != orig_snap["inventory_sha256"]
    logical_path = tmp_path / "conflict-logical.modelvault.json"
    logical_path.write_text(json.dumps(conflict_logical, indent=1), "utf-8")
    assert archived.run("import", logical_path) == 1
    assert "conflicts with an archive" in capsys.readouterr().err

    db = mv.open_db()
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    assert dict(mc.snapshot_for_model(db, 1)) == snap
    db.close()

    # Same logical inventory under a new archive UUID is a separate archive identity.
    new_id = str(uuid.uuid4())
    second_doc = mc.build_v2_manifest(
        new_id, exported_doc["created_at"], exported_doc["source"],
        exported_doc["files"], exported_doc["storage"])
    second_info = mc.validate_manifest_v2(second_doc)
    assert second_info["inventory_sha256"] != orig_snap["inventory_sha256"]  # archive_id is hashed
    second_path = tmp_path / "second-archive.modelvault.json"
    second_path.write_text(json.dumps(second_doc, indent=1), "utf-8")
    assert archived.run("import", second_path) == 0
    assert "Added owner/tiny as number 2." in capsys.readouterr().out
    db = mv.open_db()
    models = db.execute("SELECT * FROM models ORDER BY id").fetchall()
    assert [m["repo"] for m in models] == ["owner/tiny", "owner/tiny"]
    snapshots = db.execute("SELECT * FROM archive_snapshots ORDER BY model_id").fetchall()
    assert [s["archive_id"] for s in snapshots] == [orig_snap["archive_id"], new_id]
    assert all(s["state"] == "stored" for s in snapshots)
    assert [dict(s) for s in snapshots][0]["manifest_sha256"] == orig_binding["manifest_sha256"]
    assert snapshots[1]["manifest_sha256"] == second_info["manifest_sha256"]
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 2
    outbox_rows = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox ORDER BY created_at, id").fetchall()]
    assert {r["idempotency_key"] for r in outbox_rows} == {
        f"archive.record:{orig_snap['archive_id']}", f"archive.record:{new_id}"}
    by_key = {r["idempotency_key"]: r for r in outbox_rows}
    assert by_key[f"archive.record:{orig_snap['archive_id']}"]["payload"] == orig_outbox["payload"]
    new_payload = json.loads(by_key[f"archive.record:{new_id}"]["payload"])
    assert mc.validate_archive_record_payload(new_payload) == new_payload
    assert new_payload["archive_id"] == new_id
    assert new_payload["inventory_sha256"] == second_info["inventory_sha256"]
    db.close()


def test_v2_import_accepts_higher_binding_revision_as_new_archive(vault, tmp_path):
    storage2 = {**FIXTURE_DOC["storage"], "binding_revision": 2,
                "supersedes_manifest_sha256": FIXTURE_MANIFEST_SHA}
    doc = mc.build_v2_manifest(
        FIXTURE_DOC["archive_id"], FIXTURE_DOC["created_at"], FIXTURE_DOC["source"],
        FIXTURE_DOC["files"], storage2)
    info = mc.validate_manifest_v2(doc)
    assert info["manifest_sha256"] != FIXTURE_MANIFEST_SHA
    path = tmp_path / "revision-two.modelvault.json"
    path.write_text(json.dumps(doc, indent=1), "utf-8")
    assert vault.run("import", path) == 0

    db = mv.open_db()
    [model] = db.execute("SELECT * FROM models").fetchall()
    snap = dict(mc.snapshot_for_model(db, model["id"]))
    binding = dict(mc.latest_binding(db, snap["archive_id"]))
    assert snap["archive_id"] == FIXTURE_DOC["archive_id"]
    assert snap["manifest_version"] == 2
    assert snap["inventory_sha256"] == FIXTURE_INVENTORY_SHA
    assert snap["manifest_sha256"] == info["manifest_sha256"]
    assert binding["binding_revision"] == 2
    assert binding["supersedes_manifest_sha256"] == FIXTURE_MANIFEST_SHA
    assert binding["manifest_sha256"] == info["manifest_sha256"]
    assert binding["manifest_message_id"] is None
    assert model["manifest_message"] is None
    [outbox] = db.execute("SELECT * FROM sync_outbox").fetchall()
    assert json.loads(outbox["payload"])["archive_id"] == FIXTURE_DOC["archive_id"]
    assert mv.make_manifest(db, model) == doc
    assert mv.manifest_name(db, model) == \
        f"owner_example-{FIXTURE_DOC['archive_id']}.modelvault.json"
    db.close()

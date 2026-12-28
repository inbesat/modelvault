"""Phase 1 local archive lifecycle: draft snapshots, completion, sealing, dedupe."""
import hashlib
import json
import sqlite3
import uuid

import modelvault as mv
import mv_catalogue as mc
from catalogue_helpers import (
    EMPTY_PARTS, add_tg_message, git_sha1, sha256_hex, walk_ints, walk_keys,
    walk_strings,
)

CHANNEL = -1001


def write_v1_db(path, model_values, file_specs):
    """Write a baseline v1 database for migration/resume scenarios."""
    db = sqlite3.connect(str(path))
    db.executescript(mv.SCHEMA)
    db.execute("INSERT INTO models VALUES(?,?,?,?,?,?,?,?,?)", model_values)
    for spec in file_specs:
        file_id = db.execute(
            "INSERT INTO files VALUES(?,?,?,?,?,?,?)",
            (spec["id"], 1, spec["path"], spec["size"], spec["sha256"],
             spec["git_sha1"], spec["part_size"])).lastrowid
        for p in spec["parts"]:
            db.execute("INSERT INTO parts VALUES(?,?,?,?,?,?)",
                       (file_id, p["idx"], p["offset"], p["size"], p["sha256"],
                        p["message_id"]))
    db.commit()
    db.close()


def manifest_messages(tg):
    return [m for m in tg.messages.values() if m.name.endswith(".modelvault.json")]


def test_archive_seals_v2_snapshot_posts_manifest_and_enqueues_sanitized_record(archived):
    db = mv.open_db()
    model = db.execute("SELECT * FROM models WHERE id=1").fetchone()
    snap = dict(mc.snapshot_for_model(db, 1))
    archive_id = snap["archive_id"]

    assert archive_id == str(uuid.UUID(archive_id))
    assert uuid.UUID(archive_id).version == 4
    assert snap["model_id"] == 1 and snap["repo"] == "owner/tiny"
    assert snap["commit_id"] == "c" * 40 and snap["license"] == "apache-2.0"
    assert snap["source_provider"] == "huggingface" and snap["gated"] == 0
    assert snap["created_at"] == model["created"]
    assert snap["manifest_version"] == 2 and snap["state"] == "stored"
    assert snap["last_verified_at"] is None
    assert snap["recorded_at"].endswith("+00:00")
    assert len(snap["inventory_sha256"]) == 64 and len(snap["manifest_sha256"]) == 64
    total_bytes = sum(len(data) for data in archived.files.values())
    expected_parts = sum(len(mv.split_parts(len(data), mv.PART_SIZE))
                         for data in archived.files.values())
    assert (snap["file_count"], snap["part_count"], snap["total_bytes"]) == \
        (4, expected_parts, total_bytes)
    assert model["status"] == "stored" and model["verified_at"] is None

    file_rows = {r["path"]: dict(r) for r in db.execute(
        "SELECT * FROM files WHERE model_id=1").fetchall()}
    assert set(file_rows) == set(archived.files)
    for path, data in archived.files.items():
        row = file_rows[path]
        assert row["sha256"] == sha256_hex(data)
        assert row["part_size"] == mv.PART_SIZE
        if path.endswith(".gguf"):
            assert row["git_sha1"] is None
        else:
            assert row["git_sha1"] == git_sha1(data)

    sf_rows = mc.snapshot_files(db, archive_id)
    assert [r["path"] for r in sf_rows] == sorted(archived.files)
    parts_by_path_idx = {}
    for row in sf_rows:
        path = row["path"]
        data = archived.files[path]
        assert row["path_key"] == mc.path_key(path)
        assert row["size"] == len(data)
        assert row["sha256"] == sha256_hex(data)
        assert row["git_sha1"] == file_rows[path]["git_sha1"]
        assert row["part_size"] == mv.PART_SIZE
        db_parts = [dict(p) for p in db.execute(
            "SELECT * FROM parts WHERE file_id=? ORDER BY idx",
            (file_rows[path]["id"],)).fetchall()]
        assert row["part_count"] == len(db_parts) == \
            len(mv.split_parts(len(data), mv.PART_SIZE))
        if path == "empty.txt":
            assert row["part_count"] == 0
            assert row["parts_sha256"] == EMPTY_PARTS
            assert row["sha256"] == mc.EMPTY_FILE_SHA256
        else:
            assert row["parts_sha256"] == mc.parts_digest(db_parts)
            for p in db_parts:
                assert p["sha256"] == sha256_hex(
                    data[p["offset"]:p["offset"] + p["size"]])
        for p in db_parts:
            parts_by_path_idx[(path, p["idx"])] = p["message_id"]

    manifest_dir = archived.home / "manifests"
    entries = list(manifest_dir.iterdir())
    assert len(entries) == 1
    manifest_path = entries[0]
    assert manifest_path.name == f"owner_tiny-{archive_id}.modelvault.json"
    assert manifest_path.name == mv.manifest_name(db, model)
    posted = manifest_messages(archived.tg)
    assert len(posted) == 1
    manifest_msg = posted[0]
    assert manifest_msg.name == manifest_path.name
    assert manifest_msg.data == manifest_path.read_bytes()
    assert "MANIFEST" in manifest_msg.caption
    assert "owner/tiny" in manifest_msg.caption
    assert f"Archive {archive_id}" in manifest_msg.caption
    assert "Keep this message" in manifest_msg.caption

    doc = json.loads(manifest_msg.data.decode("utf-8"))
    assert doc["repo"] == "owner/tiny"
    info = mc.validate_manifest(doc)
    assert info["manifest_version"] == 2
    assert info["archive_id"] == archive_id
    assert info["inventory_sha256"] == snap["inventory_sha256"]
    assert info["manifest_sha256"] == snap["manifest_sha256"]
    assert info["source"] == {
        "provider": "huggingface", "repo": "owner/tiny", "revision": "c" * 40,
        "license": "apache-2.0", "gated": False,
    }
    assert info["storage"]["binding_revision"] == 1
    assert info["storage"]["channel"] == CHANNEL
    assert info["storage"]["supersedes_manifest_sha256"] is None
    assert info["storage"]["part_messages"] == [
        {"path": row["path"], "idx": p["idx"], "message_id": p["message_id"]}
        for row in sf_rows for p in db.execute(
            "SELECT * FROM parts WHERE file_id=? ORDER BY idx",
            (file_rows[row["path"]]["id"],)).fetchall()
    ]
    assert all("message_id" not in f for f in doc["files"])
    assert all(set(part) == {"idx", "offset", "size", "sha256"}
               for f in doc["files"] for part in f["parts"])
    assert doc == mv.make_manifest(db, model)
    assert mc.manifest_sha256_of(doc) == snap["manifest_sha256"]

    [binding] = db.execute(
        "SELECT * FROM archive_storage_bindings WHERE archive_id=?",
        (archive_id,)).fetchall()
    binding = dict(binding)
    assert binding["binding_revision"] == 1
    assert binding["storage_kind"] == "telegram"
    assert binding["channel"] == CHANNEL
    assert binding["manifest_message_id"] == manifest_msg.id
    assert binding["manifest_sha256"] == info["manifest_sha256"] == snap["manifest_sha256"]
    assert binding["supersedes_manifest_sha256"] is None
    assert binding["created_at"].endswith("+00:00")
    assert model["manifest_message"] == manifest_msg.id

    [outbox] = [dict(r) for r in db.execute("SELECT * FROM sync_outbox").fetchall()]
    assert outbox["entity_kind"] == "archive"
    assert outbox["entity_id"] == archive_id
    assert outbox["operation"] == "record"
    assert outbox["idempotency_key"] == f"archive.record:{archive_id}"
    assert outbox["state"] == "pending" and outbox["attempts"] == 0
    assert outbox["published_at"] is None and outbox["last_error"] is None
    assert outbox["next_attempt_at"] is None
    payload_text = outbox["payload"]
    payload = json.loads(payload_text)
    assert payload_text == mc.canonical_bytes(payload).decode("utf-8")
    assert outbox["payload_sha256"] == mc.canonical_sha256(payload) == \
        sha256_hex(payload_text.encode("utf-8"))
    assert mc.validate_archive_record_payload(payload) == payload
    assert payload["archive_id"] == archive_id
    assert payload["source"] == {
        "provider": "huggingface", "repo": "owner/tiny", "repo_key": "owner/tiny",
        "revision": "c" * 40, "license": "apache-2.0", "gated": False,
    }
    assert payload["manifest_version"] == 2
    assert payload["created_at"] == snap["created_at"]
    assert payload["inventory_sha256"] == snap["inventory_sha256"]
    assert payload["file_count"] == snap["file_count"] == 4
    assert payload["part_count"] == snap["part_count"] == expected_parts
    assert payload["total_bytes"] == snap["total_bytes"] == total_bytes
    assert [f["path"] for f in payload["files"]] == sorted(archived.files)
    for pf, sf in zip(payload["files"], sf_rows):
        assert set(pf) == {"path", "path_key", "size_bytes", "sha256", "git_sha1",
                           "part_size", "part_count", "parts_sha256"}
        assert pf == {
            "path": sf["path"], "path_key": sf["path_key"],
            "size_bytes": sf["size"], "sha256": sf["sha256"],
            "git_sha1": sf["git_sha1"], "part_size": sf["part_size"],
            "part_count": sf["part_count"], "parts_sha256": sf["parts_sha256"],
        }

    forbidden_keys = {
        "channel", "channel_id", "message_id", "message_ids", "manifest_message",
        "manifest_message_id", "part_messages", "access_hash", "api_id", "api_hash",
        "token", "password", "secret", "session", "storage", "location", "folder",
        "root", "drive", "mount", "destination", "file_path", "local_path",
        "model_id", "file_id", "part_id",
    }
    keys = list(walk_keys(payload))
    assert forbidden_keys.isdisjoint({k.lower() for k in keys})
    for key in keys:
        low = key.lower()
        assert "message" not in low and "channel" not in low and "storage" not in low
    message_ids = {manifest_msg.id} | set(parts_by_path_idx.values())
    assert message_ids.isdisjoint(set(walk_ints(payload)))
    for value in walk_strings(payload):
        assert str(CHANNEL) not in value
        assert str(archived.home) not in value
        assert "C:\\" not in value
        assert "hf_" not in value and "Bearer " not in value
    db.close()


def test_archiving_twice_dedupes_on_computed_sha_without_new_rows(archived, capsys):
    db = mv.open_db()
    before_messages = dict(archived.tg.messages)
    assert archived.run("owner/tiny", "--yes") == 0
    out = capsys.readouterr().out
    assert "Already in the vault as number 1." in out
    assert archived.tg.messages == before_messages
    assert db.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM archive_snapshots").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    assert len(list((archived.home / "manifests").iterdir())) == 1

    # The source listing has no SHA-256 for small files, while local files do.
    info = mv.inspect_repo("owner/tiny", None)
    assert any(f["sha256"] is None for f in info["files"])
    assert mv.same_selection(db, 1, info["files"])
    # For a small file without a source SHA-256, the stored git hash must match.
    small = db.execute("SELECT id FROM files WHERE model_id=1 AND path='README.md'").fetchone()
    original_git = db.execute("SELECT git_sha1 FROM files WHERE id=?", (small["id"],)).fetchone()[0]
    with db:
        db.execute("UPDATE files SET git_sha1=? WHERE id=?", ("0" * 40, small["id"]))
    assert not mv.same_selection(db, 1, info["files"])
    with db:
        db.execute("UPDATE files SET git_sha1=? WHERE id=?", (original_git, small["id"]))
    # For an LFS file with a source SHA-256, the stored SHA-256 must match.
    lfs = db.execute("SELECT id FROM files WHERE model_id=1 AND path='tiny-Q4_K_M.gguf'").fetchone()
    with db:
        db.execute("UPDATE files SET sha256=? WHERE id=?", ("0" * 64, lfs["id"]))
    assert not mv.same_selection(db, 1, info["files"])
    db.close()


def test_different_selection_creates_new_snapshot_same_repo_revision_channel(archived):
    db = mv.open_db()
    first_snap = dict(mc.snapshot_for_model(db, 1))
    first_snapshot_files = [dict(r) for r in mc.snapshot_files(db, first_snap["archive_id"])]
    first_file_rows = [dict(r) for r in db.execute(
        "SELECT * FROM files WHERE model_id=1 ORDER BY id").fetchall()]
    first_part_rows = [dict(r) for r in db.execute(
        "SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.model_id=1 ORDER BY p.file_id, p.idx").fetchall()]
    db.close()

    assert archived.run("owner/tiny", "--files", "config.json", "--yes") == 0
    db = mv.open_db()
    models = [dict(r) for r in db.execute("SELECT * FROM models ORDER BY id").fetchall()]
    assert [m["id"] for m in models] == [1, 2]
    assert {(m["repo"], m["commit_id"], m["channel"]) for m in models} == \
        {("owner/tiny", "c" * 40, CHANNEL)}
    assert all(m["status"] == "stored" for m in models)
    snaps = [dict(r) for r in db.execute(
        "SELECT * FROM archive_snapshots ORDER BY model_id").fetchall()]
    assert [s["model_id"] for s in snaps] == [1, 2]
    assert len({s["archive_id"] for s in snaps}) == 2
    assert snaps[0] == first_snap
    assert snaps[1]["archive_id"] == str(uuid.UUID(snaps[1]["archive_id"]))
    assert snaps[1]["manifest_version"] == 2 and snaps[1]["state"] == "stored"
    assert snaps[1]["file_count"] == 3 and snaps[1]["part_count"] == 2
    assert snaps[1]["total_bytes"] == len(archived.files["config.json"]) + \
        len(archived.files["README.md"])
    assert snaps[1]["created_at"] == models[1]["created"]
    assert snaps[1]["inventory_sha256"] and snaps[1]["manifest_sha256"]

    # The first immutable snapshot/files/parts are untouched.
    assert [dict(r) for r in mc.snapshot_files(db, first_snap["archive_id"])] == \
        first_snapshot_files
    assert [dict(r) for r in db.execute(
        "SELECT * FROM files WHERE model_id=1 ORDER BY id").fetchall()] == first_file_rows
    assert [dict(r) for r in db.execute(
        "SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.model_id=1 ORDER BY p.file_id, p.idx").fetchall()] == first_part_rows

    second_files = {r["path"] for r in db.execute(
        "SELECT path FROM files WHERE model_id=2").fetchall()}
    assert second_files == {"config.json", "README.md", "empty.txt"}
    bindings = [dict(r) for r in db.execute(
        "SELECT * FROM archive_storage_bindings ORDER BY id").fetchall()]
    assert len(bindings) == 2
    assert {b["archive_id"] for b in bindings} == {s["archive_id"] for s in snaps}
    assert all(b["binding_revision"] == 1 and b["supersedes_manifest_sha256"] is None
               for b in bindings)
    manifests = sorted((archived.home / "manifests").iterdir())
    assert len(manifests) == 2
    assert {p.name for p in manifests} == {
        f"owner_tiny-{snaps[0]['archive_id']}.modelvault.json",
        f"owner_tiny-{snaps[1]['archive_id']}.modelvault.json",
    }
    outbox_rows = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox ORDER BY created_at, id").fetchall()]
    assert len(outbox_rows) == 2
    assert {r["idempotency_key"] for r in outbox_rows} == {
        f"archive.record:{snaps[0]['archive_id']}",
        f"archive.record:{snaps[1]['archive_id']}",
    }
    db.close()


def test_resumed_legacy_draft_computes_missing_sha_and_upgrades_to_v2(model):
    part_size = mv.PART_SIZE
    gguf = model.files["tiny-Q4_K_M.gguf"]
    readme = model.files["README.md"]
    config = model.files["config.json"]
    gguf_plan = mv.split_parts(len(gguf), part_size)
    first_gguf_size = gguf_plan[0][1]
    add_tg_message(model.tg, 501, "README.md", readme)
    add_tg_message(model.tg, 502, "tiny-Q4_K_M.gguf.part001", gguf[:first_gguf_size])
    created = "2026-12-05T10:11:12+00:00"
    write_v1_db(
        mv.DB_FILE,
        (1, "owner/tiny", "c" * 40, "apache-2.0", CHANNEL, created, "incomplete", None, None),
        [
            {"id": 11, "path": "README.md", "size": len(readme), "sha256": None,
             "git_sha1": git_sha1(readme), "part_size": part_size,
             "parts": [{"idx": 0, "offset": 0, "size": len(readme),
                        "sha256": sha256_hex(readme), "message_id": 501}]},
            {"id": 12, "path": "config.json", "size": len(config), "sha256": None,
             "git_sha1": git_sha1(config), "part_size": part_size, "parts": []},
            {"id": 13, "path": "empty.txt", "size": 0, "sha256": None,
             "git_sha1": git_sha1(b""), "part_size": part_size, "parts": []},
            {"id": 14, "path": "tiny-Q4_K_M.gguf", "size": len(gguf),
             "sha256": sha256_hex(gguf), "git_sha1": None, "part_size": part_size,
             "parts": [{"idx": 0, "offset": 0, "size": first_gguf_size,
                        "sha256": sha256_hex(gguf[:first_gguf_size]), "message_id": 502}]},
        ],
    )
    assert model.run("owner/tiny", "--yes") == 0
    assert list((model.home / "backups").glob("vault-v0-*.db"))

    db = mv.open_db()
    snap = dict(mc.snapshot_for_model(db, 1))
    archive_id = snap["archive_id"]
    assert snap["manifest_version"] == 2 and snap["state"] == "stored"
    assert snap["created_at"] == created
    assert snap["gated"] == 0          # NULL from the v1 migration becomes false
    assert snap["inventory_sha256"] and snap["manifest_sha256"]
    assert snap["file_count"] == 4
    assert snap["part_count"] == sum(len(mv.split_parts(len(d), part_size))
                                     for d in model.files.values())
    assert snap["total_bytes"] == sum(len(d) for d in model.files.values())
    files = {r["path"]: dict(r) for r in db.execute(
        "SELECT * FROM files WHERE model_id=1").fetchall()}
    for path, data in model.files.items():
        assert files[path]["sha256"] == sha256_hex(data), path
    assert files["empty.txt"]["sha256"] == mc.EMPTY_FILE_SHA256
    assert files["README.md"]["git_sha1"] == git_sha1(readme)
    assert files["config.json"]["git_sha1"] == git_sha1(config)

    readme_part = db.execute(
        "SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.model_id=1 AND f.path='README.md'").fetchone()
    assert readme_part["message_id"] == 501
    gguf_parts = db.execute(
        "SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.model_id=1 AND f.path='tiny-Q4_K_M.gguf' ORDER BY p.idx").fetchall()
    assert len(gguf_parts) == 4
    assert gguf_parts[0]["message_id"] == 502
    assert len({p["message_id"] for p in gguf_parts}) == 4
    # Four new part messages (config + 3 remaining weight parts) and one manifest.
    assert len(model.tg.messages) == 7
    assert model.tg.messages[501].data == readme
    assert model.tg.messages[502].data == gguf[:first_gguf_size]

    sf_by_path = {r["path"]: dict(r) for r in mc.snapshot_files(db, archive_id)}
    for path, data in model.files.items():
        assert sf_by_path[path]["sha256"] == sha256_hex(data)
        if path == "empty.txt":
            assert sf_by_path[path]["parts_sha256"] == EMPTY_PARTS
        else:
            db_parts = [dict(p) for p in db.execute(
                "SELECT * FROM parts WHERE file_id=? ORDER BY idx", (files[path]["id"],)).fetchall()]
            assert sf_by_path[path]["parts_sha256"] == mc.parts_digest(db_parts)

    [binding] = [dict(r) for r in db.execute(
        "SELECT * FROM archive_storage_bindings WHERE archive_id=?", (archive_id,)).fetchall()]
    assert binding["binding_revision"] == 1 and binding["channel"] == CHANNEL
    assert binding["manifest_sha256"] == snap["manifest_sha256"]
    assert binding["supersedes_manifest_sha256"] is None
    [posted] = manifest_messages(model.tg)
    assert posted.id == binding["manifest_message_id"]
    assert posted.name == f"owner_tiny-{archive_id}.modelvault.json"
    doc = json.loads(posted.data.decode("utf-8"))
    info = mc.validate_manifest(doc)
    assert info["source"]["gated"] is False
    assert info["created_at"] == created
    assert info["manifest_sha256"] == binding["manifest_sha256"]
    assert info["inventory_sha256"] == snap["inventory_sha256"]
    assert [p["message_id"] for p in info["storage"]["part_messages"]
            if p["path"] == "README.md"] == [501]
    assert info["storage"]["part_messages"][2]["path"] == "tiny-Q4_K_M.gguf"

    model_row = db.execute("SELECT * FROM models WHERE id=1").fetchone()
    assert model_row["status"] == "stored" and model_row["verified_at"] is None
    assert model_row["manifest_message"] == posted.id
    [outbox] = [dict(r) for r in db.execute("SELECT * FROM sync_outbox").fetchall()]
    assert outbox["idempotency_key"] == f"archive.record:{archive_id}"
    payload = json.loads(outbox["payload"])
    assert mc.validate_archive_record_payload(payload) == payload
    assert payload["archive_id"] == archive_id and payload["created_at"] == created
    assert payload["inventory_sha256"] == snap["inventory_sha256"]
    assert [e["kind"] for e in db.execute(
        "SELECT kind FROM events WHERE model_id=1 ORDER BY id").fetchall()] == ["archived"]
    db.close()


def test_legacy_draft_readback_rejects_wrong_git_hash_without_sealing(model, capsys):
    readme = model.files["README.md"]
    corrupt = b"# evil\n"
    assert len(corrupt) == len(readme) == 7
    add_tg_message(model.tg, 601, "README.md", corrupt)
    created = "2026-12-05T10:11:12+00:00"
    write_v1_db(
        mv.DB_FILE,
        (1, "owner/tiny", "c" * 40, "apache-2.0", CHANNEL, created, "incomplete", None, None),
        [
            {"id": 11, "path": "README.md", "size": len(readme), "sha256": None,
             "git_sha1": git_sha1(readme), "part_size": mv.PART_SIZE,
             "parts": [{"idx": 0, "offset": 0, "size": len(readme),
                        "sha256": sha256_hex(corrupt), "message_id": 601}]},
        ],
    )
    assert model.run("owner/tiny", "--yes") == 1
    captured = capsys.readouterr()
    assert "doesn't match Hugging Face's checksum" in captured.err
    assert "Traceback" not in captured.err
    db = mv.open_db()
    snap = dict(mc.snapshot_for_model(db, 1))
    assert snap["manifest_version"] == 1
    assert snap["state"] == "incomplete"
    assert snap["inventory_sha256"] is None and snap["manifest_sha256"] is None
    [file_row] = db.execute("SELECT * FROM files WHERE model_id=1").fetchall()
    assert file_row["sha256"] is None
    assert db.execute("SELECT COUNT(*) FROM archive_storage_bindings").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    manifest_dir = model.home / "manifests"
    assert not manifest_dir.exists() or not list(manifest_dir.glob("*.json"))
    db.close()


def test_completion_creates_draft_snapshot_when_row_has_none(model, capsys):
    db = mv.open_db()
    created = "2026-12-06T07:08:09+00:00"
    with db:
        model_id = db.execute(
            "INSERT INTO models(repo, commit_id, license, channel, created, status) "
            "VALUES(?,?,?,?,?,'incomplete')",
            ("owner/tiny", "c" * 40, "apache-2.0", CHANNEL, created)).lastrowid
        for path, data in sorted(model.files.items()):
            is_lfs = path.endswith(".gguf")
            db.execute(
                "INSERT INTO files(model_id, path, size, sha256, git_sha1, part_size) "
                "VALUES(?,?,?,?,?,?)",
                (model_id, path, len(data),
                 sha256_hex(data) if is_lfs else None,
                 None if is_lfs else git_sha1(data), mv.PART_SIZE))
    assert mc.snapshot_for_model(db, model_id) is None
    db.close()

    assert model.run("owner/tiny", "--yes") == 0
    assert "Continuing the unfinished archive" in capsys.readouterr().out
    db = mv.open_db()
    snap = dict(mc.snapshot_for_model(db, model_id))
    assert snap["archive_id"] == str(uuid.UUID(snap["archive_id"]))
    assert snap["manifest_version"] == 2 and snap["state"] == "stored"
    assert snap["created_at"] == created and snap["gated"] == 0
    assert snap["inventory_sha256"] and snap["manifest_sha256"]
    binding = dict(mc.latest_binding(db, snap["archive_id"]))
    assert binding["binding_revision"] == 1
    assert binding["manifest_sha256"] == snap["manifest_sha256"]
    assert binding["channel"] == CHANNEL and binding["manifest_message_id"] is not None
    files = {r["path"]: r for r in db.execute(
        "SELECT * FROM files WHERE model_id=?", (model_id,)).fetchall()}
    for path, data in model.files.items():
        assert files[path]["sha256"] == sha256_hex(data)
    assert files["empty.txt"]["sha256"] == mc.EMPTY_FILE_SHA256
    assert db.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 1
    db.close()


def test_reissued_manifest_uses_next_binding_revision_and_overwrites_cache(archived):
    db = mv.open_db()
    old_snap = dict(mc.snapshot_for_model(db, 1))
    archive_id = old_snap["archive_id"]
    old_binding = dict(mc.latest_binding(db, archive_id))
    [old_outbox] = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox WHERE entity_kind='archive' AND operation='record'").fetchall()]
    [manifest_path] = list((archived.home / "manifests").iterdir())
    old_bytes = manifest_path.read_bytes()
    old_doc = json.loads(old_bytes.decode("utf-8"))
    old_manifest_msg_id = old_binding["manifest_message_id"]
    bad_part = db.execute(
        "SELECT p.*, f.path FROM parts p JOIN files f ON f.id=p.file_id "
        "WHERE f.model_id=1 AND f.path='tiny-Q4_K_M.gguf' AND p.idx=1").fetchone()
    bad_part = dict(bad_part)
    db.close()

    archived.tg.corrupt(bad_part["message_id"])
    before_tg_count = len(archived.tg.messages)
    assert archived.run("repair", 1, "--yes") == 0
    assert len(archived.tg.messages) == before_tg_count + 2  # one part + one manifest
    assert bad_part["message_id"] in archived.tg.messages
    same_name = [m for m in archived.tg.messages.values()
                 if m.name == manifest_path.name]
    assert len(same_name) == 2
    old_msg = next(m for m in same_name if m.id == old_manifest_msg_id)
    new_msg = next(m for m in same_name if m.id != old_manifest_msg_id)
    assert old_msg.data == old_bytes
    assert new_msg.data == manifest_path.read_bytes()
    new_doc = json.loads(new_msg.data.decode("utf-8"))
    assert new_doc != old_doc

    db = mv.open_db()
    bindings = [dict(r) for r in db.execute(
        "SELECT * FROM archive_storage_bindings WHERE archive_id=? "
        "ORDER BY binding_revision", (archive_id,)).fetchall()]
    assert [b["binding_revision"] for b in bindings] == [1, 2]
    assert bindings[0] == old_binding
    new_binding = bindings[1]
    assert new_binding["supersedes_manifest_sha256"] == old_binding["manifest_sha256"]
    assert new_binding["channel"] == CHANNEL
    assert new_binding["manifest_message_id"] == new_msg.id
    info = mc.validate_manifest(new_doc)
    assert info["archive_id"] == archive_id
    assert info["storage"]["binding_revision"] == 2
    assert info["storage"]["supersedes_manifest_sha256"] == old_binding["manifest_sha256"]
    assert info["manifest_sha256"] == new_binding["manifest_sha256"]
    assert info["inventory_sha256"] == old_snap["inventory_sha256"] == \
        old_doc["inventory_sha256"]
    assert new_doc["files"] == old_doc["files"]
    old_pairs = {(m["path"], m["idx"]): m["message_id"]
                 for m in old_doc["storage"]["part_messages"]}
    new_pairs = {(m["path"], m["idx"]): m["message_id"]
                 for m in info["storage"]["part_messages"]}
    changed = {key for key in old_pairs if old_pairs[key] != new_pairs[key]}
    assert changed == {("tiny-Q4_K_M.gguf", 1)}
    assert new_pairs[("tiny-Q4_K_M.gguf", 1)] != bad_part["message_id"]

    snap = dict(mc.snapshot_for_model(db, 1))
    assert snap["manifest_sha256"] == new_binding["manifest_sha256"]
    assert snap["inventory_sha256"] == old_snap["inventory_sha256"]
    assert snap["state"] == "stored" and snap["last_verified_at"] is None
    model_row = db.execute("SELECT * FROM models WHERE id=1").fetchone()
    assert model_row["status"] == "stored" and model_row["verified_at"] is None
    assert model_row["manifest_message"] == new_msg.id
    assert len(list((archived.home / "manifests").iterdir())) == 1
    assert manifest_path.read_bytes() == new_msg.data
    archive_outbox = [dict(r) for r in db.execute(
        "SELECT * FROM sync_outbox WHERE entity_kind='archive' AND operation='record'")
        .fetchall()]
    assert archive_outbox == [old_outbox]
    assert db.execute("SELECT COUNT(*) FROM verification_runs").fetchone()[0] == 0
    db.close()


def test_storing_the_same_version_again_continues_an_interrupted_upload(model):
    """The website always names the files, so its Store button has to find the unfinished upload too."""
    again = ("archive", "owner/tiny", "--pick", "tiny-Q4_K_M.gguf", "--yes")
    model.tg.offline_from = 9
    assert model.run(*again) == 1
    model.tg.offline_from = None
    sent = len(model.tg.messages)
    assert sent
    assert model.run(*again) == 0
    db = mv.open_db()
    [m] = db.execute("SELECT * FROM models").fetchall()
    parts = db.execute("SELECT COUNT(*) FROM parts").fetchone()[0]
    db.close()
    assert m["status"] == "stored"
    assert len(model.tg.messages) == parts + 1, "nothing was uploaded twice, and there is one manifest"

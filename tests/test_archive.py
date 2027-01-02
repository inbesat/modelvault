import json

import modelvault as mv
from conftest import blob


def statuses():
    db = mv.open_db()
    rows = [r["status"] for r in db.execute("SELECT status FROM models ORDER BY id")]
    db.close()
    return rows


def weight_parts():
    db = mv.open_db()
    rows = db.execute("SELECT p.* FROM parts p JOIN files f ON f.id=p.file_id "
                      "WHERE f.path LIKE '%.gguf' ORDER BY idx").fetchall()
    db.close()
    return rows


def test_archive_splits_uploads_and_stores(archived):
    parts = weight_parts()
    assert len(parts) == 4
    joined = b"".join(archived.tg.messages[p["message_id"]].data for p in parts)
    assert joined == archived.files["tiny-Q4_K_M.gguf"]
    assert statuses() == ["stored"]
    assert archived.tg.max_in_flight <= mv.IN_FLIGHT


def test_archive_leaves_no_weights_on_disk(archived):
    on_disk = sum(p.stat().st_size for p in archived.tmp.rglob("*") if p.is_file())
    assert on_disk < 100_000 < len(archived.files["tiny-Q4_K_M.gguf"])


def test_archiving_twice_uploads_nothing_new(archived, capsys):
    before = dict(archived.tg.messages)
    assert archived.run("owner/tiny", "--yes") == 0
    assert archived.tg.messages == before
    assert "Already in the vault" in capsys.readouterr().out


def test_saying_no_archives_nothing(model, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _p: "n")
    assert model.run("owner/tiny") == 0
    assert not model.tg.messages and statuses() == []


def test_brief_connection_loss_is_retried(model):
    model.tg.drop_blocks = {5}
    model.hub.cuts = [300_000, 0]
    assert model.run("owner/tiny", "--yes") == 0
    assert model.run("verify", 1) == 0


def test_single_block_drop_retries_block_without_redownloading_part(model):
    model.tg.drop_blocks = {5}
    assert model.run("owner/tiny", "--yes") == 0
    gguf_ranges = [r.headers["range"] for r in model.hub.requests if r.url.path.endswith(".gguf")]
    assert len(gguf_ranges) == 4, "per-block retry should not re-download the part from Hugging Face"
    assert model.run("verify", 1) == 0


def test_stopped_upload_resumes_from_the_last_finished_part(model):
    model.tg.offline_from = 9     # 2 small files, then part 1 of the weights and some of part 2
    assert model.run("owner/tiny", "--yes") == 1
    assert statuses() == ["incomplete"]
    first = [p["message_id"] for p in weight_parts()]
    assert 1 <= len(first) < 4

    model.tg.offline_from = None
    model.hub.requests.clear()
    assert model.run("owner/tiny", "--yes") == 0
    assert [p["message_id"] for p in weight_parts()][:len(first)] == first
    starts = [int(r.headers["range"][6:].split("-")[0]) for r in model.hub.requests
              if r.url.path.endswith(".gguf")]
    assert min(starts) == len(first) * mv.PART_SIZE
    assert model.run("verify", 1) == 0
    assert statuses() == ["verified"]


def test_long_flood_wait_stops_politely(model, capsys):
    model.tg.flood_at = 5
    assert model.run("owner/tiny", "--yes") == 1
    assert "11 minute break" in capsys.readouterr().err
    assert statuses() == ["incomplete"]


def test_download_that_differs_from_the_published_hash_is_not_kept(model, capsys):
    good = model.hub.model_info("owner/tiny")
    model.hub.model_info = lambda *a, **k: good
    model.files["tiny-Q4_K_M.gguf"] = blob(10 * mv.BLOCK + 12345, seed=2)
    assert model.run("owner/tiny", "--yes") == 1
    assert "checksum" in capsys.readouterr().err
    assert weight_parts() == [] and statuses() == ["incomplete"]


def test_verify_finds_a_corrupted_part(archived, capsys):
    archived.tg.corrupt(weight_parts()[1]["message_id"])
    assert archived.run("verify", 1) == 1
    assert "doesn't match" in capsys.readouterr().err
    assert statuses() == ["damaged"]


def test_verify_finds_a_missing_part(archived, capsys):
    del archived.tg.messages[weight_parts()[2]["message_id"]]
    assert archived.run("verify", 1) == 1
    assert "missing" in capsys.readouterr().err
    assert statuses() == ["damaged"]


def test_lost_connection_during_verify_is_not_called_damage(archived):
    archived.tg.cut_downloads = [None, None, 1]
    assert archived.run("verify", 1) == 1
    assert statuses() == ["stored"]


def test_manifest_rebuilds_a_lost_catalogue(archived):
    manifest = next((archived.home / "manifests").iterdir())
    posted = [m for m in archived.tg.messages.values() if m.name.endswith(".modelvault.json")]
    assert json.loads(posted[0].data) == json.loads(manifest.read_text("utf-8"))
    mv.DB_FILE.unlink()
    assert archived.run("import", manifest) == 0
    assert archived.run("verify", 1) == 0
    assert archived.run("import", manifest) == 1


def test_import_refuses_other_files(vault, tmp_path):
    junk = tmp_path / "x.json"
    junk.write_text("[]", "utf-8")
    assert vault.run("import", junk) == 1
    assert statuses() == []


def test_selftest_passes_and_cleans_up(vault, capsys, monkeypatch):
    monkeypatch.setattr(mv, "PART_SIZE", 3600 * mv.BLOCK)
    assert vault.run("selftest", "--mb", 5) == 0
    assert "PASSED: 2 parts" in capsys.readouterr().out
    assert vault.tg.messages == {}


def test_missing_model_and_gated_refusal_are_explained(vault, capsys):
    assert vault.run("owner/none", "--yes") == 1
    assert "deleted, private or misspelled" in capsys.readouterr().err


def test_being_offline_is_explained(model, capsys):
    model.hub.offline = True
    assert model.run("owner/tiny", "--yes") == 1
    assert "Hugging Face didn't answer" in capsys.readouterr().err


def test_list_shows_the_archive(archived, capsys):
    assert archived.run("list") == 0
    out = capsys.readouterr().out
    assert "owner/tiny" in out and "stored" in out and "5.3 MB" in out


def test_resume_rechecks_missing_and_wrong_size_checkpoints(model):
    model.tg.offline_from = 9
    assert model.run("owner/tiny", "--yes") == 1
    saved = list(model.tg.messages)
    assert len(saved) >= 3
    del model.tg.messages[saved[0]]
    model.tg.messages[saved[-1]].document.size += 1
    model.tg.offline_from = None
    assert model.run("archive", "owner/tiny", "--resume-id", 1, "--yes") == 0
    db = mv.open_db()
    try:
        kept = {p["message_id"] for p in db.execute("SELECT message_id FROM parts")}
        assert kept.intersection(saved) == set(saved[1:-1])
    finally:
        db.close()
    assert model.run("verify", 1) == 0


def test_failed_resume_lookup_keeps_checkpoints(model, monkeypatch):
    model.tg.offline_from = 9
    assert model.run("owner/tiny", "--yes") == 1
    before = weight_parts()
    assert before

    async def unavailable(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(type(model.tg.client()), "get_messages", unavailable)
    assert model.run("owner/tiny", "--yes") == 1
    assert weight_parts() == before

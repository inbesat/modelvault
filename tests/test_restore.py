import shutil
from types import SimpleNamespace

import pytest

import modelvault as mv
from conftest import blob

WEIGHTS = "tiny-Q4_K_M.gguf"


@pytest.fixture
def out(archived):
    return archived.tmp / "out"


def restored(out):
    folder = out / "owner_tiny"
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_restores_byte_for_byte_after_the_original_is_gone(archived, out):
    archived.hub.repos.clear()
    archived.hub.offline = True
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files


def test_files_already_correct_are_not_downloaded_again(archived, out):
    archived.run("restore", 1, out)
    archived.tg.download_offsets.clear()
    assert archived.run("restore", 1, out) == 0
    assert archived.tg.download_offsets == []


def damage_on_disk(out):
    target = out / "owner_tiny" / WEIGHTS
    changed = b"not the original" + target.read_bytes()[16:]
    target.write_bytes(changed)
    return target, changed


def test_same_size_but_different_file_is_noticed_and_left_alone(archived, out, monkeypatch, capsys):
    archived.run("restore", 1, out)
    target, changed = damage_on_disk(out)
    monkeypatch.setattr("builtins.input", lambda _p: "")
    assert archived.run("restore", 1, out) == 1
    assert target.read_bytes() == changed
    assert WEIGHTS in capsys.readouterr().out


def test_different_file_is_replaced_when_the_owner_agrees(archived, out, monkeypatch):
    archived.run("restore", 1, out)
    damage_on_disk(out)
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files


def test_replace_option_skips_the_question(archived, out):
    archived.run("restore", 1, out)
    damage_on_disk(out)
    assert archived.run("restore", 1, out, "--replace") == 0
    assert restored(out) == archived.files


def stop_partway(archived, out, chunks=1):
    """Break the download inside the weights' second part (3 small files come first, one empty)."""
    archived.hub.repos.clear()      # otherwise the original would be used instead
    archived.tg.cut_downloads = [None, None, None, chunks]
    assert archived.run("restore", 1, out) == 1
    archived.tg.download_offsets.clear()
    archived.tg.cut_downloads.clear()


def test_interrupted_restore_continues_inside_the_part(archived, out):
    stop_partway(archived, out)
    assert archived.run("restore", 1, out) == 0
    assert archived.tg.download_offsets == [mv.BLOCK, 0, 0]   # rest of part 2, then parts 3 and 4
    assert restored(out) == archived.files


def test_unusable_leftovers_are_downloaded_again(archived, out):
    stop_partway(archived, out)
    partial = next((out / "owner_tiny").glob("*partial"))
    data = bytearray(partial.read_bytes())
    data[3 * mv.BLOCK + 5] ^= 0xFF
    partial.write_bytes(data)
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files


def test_corrupted_part_never_becomes_a_finished_file(archived, out, capsys):
    db = mv.open_db()
    part = db.execute("SELECT message_id FROM parts JOIN files ON files.id=file_id "
                      "WHERE path LIKE '%.gguf' AND idx=2").fetchone()
    db.close()
    archived.tg.corrupt(part["message_id"])
    archived.hub.repos.clear()
    assert archived.run("restore", 1, out) == 1
    assert "doesn't match" in capsys.readouterr().err
    assert WEIGHTS not in restored(out)


def test_unfinished_archive_is_not_restored(model, capsys):
    model.tg.offline_from = 9
    model.run("owner/tiny", "--yes")
    assert model.run("restore", 1, model.tmp / "out") == 1
    assert "isn't finished" in capsys.readouterr().err


def test_too_little_disk_space_is_refused(archived, out, monkeypatch, capsys):
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: SimpleNamespace(free=1000))
    assert archived.run("restore", 1, out) == 1
    assert "enough space" in capsys.readouterr().err


def test_a_file_error_is_explained(archived, out, monkeypatch, capsys):
    def locked(*_a):
        raise PermissionError(13, "in use by another program")
    monkeypatch.setattr(mv.os, "replace", locked)
    assert archived.run("restore", 1, out) == 1
    assert "in use by another program" in capsys.readouterr().err


@pytest.mark.parametrize("paths", [["../evil.txt"], ["README.md", "readme.md"], ["a/B/x", "A/b/X"]])
def test_names_that_cannot_be_restored_safely_are_refused_before_upload(vault, paths, capsys):
    vault.hub.add("owner/odd", {p: b"x" + p.encode() for p in paths} | {"w.gguf": blob(100)})
    assert vault.run("owner/odd", "--yes") == 1
    assert "name" in capsys.readouterr().err
    assert vault.tg.messages == {}


@pytest.mark.skipif(mv.os.name != "nt", reason="Windows device names")
@pytest.mark.parametrize("name", ["NUL", "con.txt", "a/COM1.json", "trailing.", "space "])
def test_windows_device_names_are_refused(tmp_path, name):
    with pytest.raises(mv.VaultError):
        mv.safe_target(tmp_path, name)


def test_control_characters_from_a_repo_never_reach_the_terminal(vault, capsys):
    vault.hub.add("owner/loud", {"m.gguf": blob(100)}, licence="mit\x1b[2J\nVerified")
    assert vault.run("owner/loud", "--yes") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\nVerified" not in out


def test_restore_does_not_claim_unrelated_partial(archived, out):
    folder = out / "owner_tiny"
    folder.mkdir(parents=True)
    unrelated = folder / (WEIGHTS + ".modelvault-partial")
    unrelated.write_bytes(b"unrelated data")
    assert archived.run("restore", 1, out) == 0
    assert unrelated.read_bytes() == b"unrelated data"
    assert (folder / WEIGHTS).read_bytes() == archived.files[WEIGHTS]


def test_replaced_scratch_file_is_left_alone(archived, out):
    stop_partway(archived, out)
    partial = next((out / "owner_tiny").glob("*partial"))
    partial.rename(out / "old")
    partial.write_bytes(b"someone else's file")
    assert archived.run("restore", 1, out) == 0
    assert partial.read_bytes() == b"someone else's file"
    assert restored(out)[WEIGHTS] == archived.files[WEIGHTS]

import json

import pytest

import modelvault as mv
import mv_copies
from conftest import blob
from test_restore import WEIGHTS, restored


@pytest.fixture
def out(archived):
    return archived.tmp / "out"


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(mv, "get_token", lambda: "hf_fake")


@pytest.fixture
def answers(monkeypatch):
    """Answer questions in order, and keep what was asked."""
    asked, replies = [], []

    def reply(prompt):
        asked.append(prompt)
        return replies.pop(0)
    monkeypatch.setattr("builtins.input", reply)
    return replies, asked


@pytest.fixture
def drive(archived):
    folder = archived.tmp / "drive"
    folder.mkdir()
    assert archived.run("export", 1, folder) == 0
    return folder


def copies():
    db = mv.open_db()
    rows = [dict(r) for r in db.execute("SELECT * FROM copies ORDER BY id")]
    db.close()
    return rows


def lose_telegram(v):
    v.tg.messages.clear()


# ---------------------------------------------------------------- export

def test_export_writes_a_checked_copy_with_its_manifest(archived, drive):
    folder = drive / "owner_tiny"
    assert {p: (folder / p).read_bytes() for p in archived.files} == archived.files
    [manifest] = folder.glob("*.modelvault.json")
    assert json.loads(manifest.read_text("utf-8"))["repo"] == "owner/tiny"
    [copy] = copies()
    assert (copy["kind"], copy["status"], copy["location"]) == ("drive", "ready", str(folder.resolve()))


def test_export_reads_the_drive_back_before_calling_it_a_copy(archived, monkeypatch, capsys):
    real = mv.os.replace

    def bad_drive(src, dst):
        real(src, dst)
        if dst.name == WEIGHTS:
            dst.write_bytes(b"\0" * dst.stat().st_size)
    monkeypatch.setattr(mv.os, "replace", bad_drive)
    assert archived.run("export", 1, archived.tmp) == 1
    assert "drive" in capsys.readouterr().err
    assert copies() == []


def test_export_twice_keeps_one_entry(archived, drive):
    assert archived.run("export", 1, drive) == 0
    assert len(copies()) == 1


def test_export_shows_in_history_and_list(archived, drive, capsys):
    archived.run("history", 1)
    archived.run("list")
    out = capsys.readouterr().out
    assert "second copy" in out and str(drive) in out


def test_a_drive_that_cannot_hold_big_files_is_refused(archived, monkeypatch, capsys):
    monkeypatch.setattr(mv, "file_system", lambda _p: "FAT32")
    monkeypatch.setattr(mv, "FAT32_LIMIT", 1000)
    assert archived.run("export", 1, archived.tmp) == 1
    assert "exFAT" in capsys.readouterr().err


# ---------------------------------------------------------------- restore from other copies

def test_restore_uses_the_drive_when_telegram_lost_the_files(archived, drive, out, capsys):
    lose_telegram(archived)
    archived.hub.repos.clear()
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files
    assert "drive" in capsys.readouterr().out


def test_restore_works_when_telegram_cannot_be_reached(archived, drive, out, monkeypatch):
    async def refused(_cfg):
        raise mv.VaultError("The Telegram login has expired. Run setup again.")
    monkeypatch.setattr(mv, "connect", refused)
    archived.hub.repos.clear()
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files


def test_restore_works_without_a_telegram_setup(archived, drive, out):
    mv.CONFIG.unlink()
    archived.hub.repos.clear()
    assert archived.run("restore", 1, out) == 0


def test_one_bad_telegram_part_is_taken_from_the_original(archived, out):
    bad = [m for m in archived.tg.messages.values() if m.name.endswith("part002")]
    archived.tg.corrupt(bad[0].id)
    archived.hub.requests.clear()
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files
    assert len(archived.hub.requests) == 1


def test_an_original_that_changed_is_not_accepted(archived, out, capsys):
    lose_telegram(archived)
    archived.files[WEIGHTS] = blob(10 * mv.BLOCK + 12345, seed=9)
    assert archived.run("restore", 1, out) == 1
    assert WEIGHTS not in restored(out)


def test_a_damaged_drive_copy_is_not_accepted(archived, drive, out, capsys):
    lose_telegram(archived)
    archived.hub.repos.clear()
    target = drive / "owner_tiny" / WEIGHTS
    target.write_bytes(b"x" + target.read_bytes()[1:])
    assert archived.run("restore", 1, out) == 1
    assert WEIGHTS not in restored(out)
    err = capsys.readouterr().err
    assert "Telegram" in err and "drive" in err and "original" in err


def test_restore_from_a_chosen_copy_leaves_telegram_alone(archived, drive, out):
    archived.tg.download_offsets.clear()
    assert archived.run("restore", 1, out, "--from", "drive") == 0
    assert archived.tg.download_offsets == []
    assert restored(out) == archived.files


def test_restore_from_a_copy_that_does_not_exist(archived, out, capsys):
    assert archived.run("restore", 1, out, "--from", "mirror") == 1
    assert "no private Hugging Face copy" in capsys.readouterr().err


def test_a_full_disk_is_not_blamed_on_telegram(archived, out, monkeypatch, capsys):
    async def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(mv, "restore_part", full)
    assert archived.run("restore", 1, out) == 1
    assert "No space left" in capsys.readouterr().err


# ---------------------------------------------------------------- repair from other copies

def test_repair_uses_the_drive_when_the_original_is_gone(archived, drive):
    bad = next(m for m in archived.tg.messages.values() if m.name.endswith("part002"))
    archived.tg.corrupt(bad.id)
    archived.hub.repos.clear()
    assert archived.run("repair", 1, "--yes") == 0
    assert archived.run("verify", 1) == 0


def test_repair_skips_a_bad_drive_copy_without_uploading_it(archived, drive):
    bad = next(m for m in archived.tg.messages.values() if m.name.endswith("part002"))
    archived.tg.corrupt(bad.id)
    target = drive / "owner_tiny" / WEIGHTS
    target.write_bytes(b"\0" * target.stat().st_size)
    before = len(archived.tg.messages)
    assert archived.run("repair", 1, "--yes") == 0
    assert len(archived.tg.messages) == before + 2      # the part and the new manifest
    assert archived.run("verify", 1) == 0


# ---------------------------------------------------------------- mirror

def test_mirror_shows_the_size_and_asks_before_copying(archived, token, answers, capsys):
    replies, asked = answers
    replies.append("")
    archived.hub.used["owner/tiny"] = 7_000_000_000
    assert archived.run("mirror", 1) == 0
    out = capsys.readouterr().out
    assert "7.0 GB" in out and "100.0 GB" in out
    assert archived.hub.duplicated == [] and copies() == []
    assert "[y/N]" in asked[0]


def test_mirror_makes_a_private_copy_and_waits_for_it(archived, token, answers):
    answers[0].append("y")
    archived.hub.pending = 3
    assert archived.run("mirror", 1) == 0
    assert archived.hub.duplicated == [("owner/tiny", "me/owner-tiny")]
    assert archived.hub.repos["me/owner-tiny"].private
    [copy] = copies()
    assert (copy["kind"], copy["status"], copy["location"]) == ("mirror", "ready", "me/owner-tiny")


def test_a_copy_that_never_finishes_is_not_called_ready(archived, token, answers, capsys):
    replies, _ = answers
    replies.append("y")
    archived.hub.pending = 10_000
    assert archived.run("mirror", 1) == 1
    assert "still copying" in capsys.readouterr().err
    assert copies()[0]["status"] == "pending"
    archived.hub.pending = 0
    assert archived.run("mirror", 1) == 0            # continues, without copying or asking again
    assert len(archived.hub.duplicated) == 1
    assert copies()[0]["status"] == "ready"


def test_mirror_over_the_storage_limit_is_refused(archived, token, capsys):
    archived.hub.used["owner/tiny"] = 60_000_000_000
    archived.hub.add("me/other", {"a": b"a"}, private=True)
    archived.hub.used["me/other"] = 50_000_000_000
    archived.hub.add("me/public", {"a": b"a"})
    archived.hub.used["me/public"] = 900_000_000_000
    assert archived.run("mirror", 1, "--yes") == 1
    assert "110.0 GB" in capsys.readouterr().err
    assert archived.hub.duplicated == []


def change_original(v):
    v.hub.repos["owner/tiny"].commit = "d" * 40
    v.hub.repos["owner/tiny"].files = {**v.files, WEIGHTS: blob(5 * mv.BLOCK, seed=4)}


def test_mirror_warns_when_the_original_has_changed(archived, token, answers, capsys):
    replies, asked = answers
    change_original(archived)
    replies.append("n")
    archived.run("mirror", 1)
    assert "changed since" in capsys.readouterr().out
    assert archived.hub.duplicated == []


def test_yes_alone_does_not_accept_a_changed_original(archived, token, capsys):
    change_original(archived)
    assert archived.run("mirror", 1, "--yes") == 1
    assert "--accept-newer" in capsys.readouterr().err
    assert archived.hub.duplicated == []


def test_a_copy_of_a_newer_version_is_marked_partial(archived, token, capsys):
    change_original(archived)
    assert archived.run("mirror", 1, "--yes", "--accept-newer") == 0
    assert copies()[0]["status"] == "partial"
    assert WEIGHTS in capsys.readouterr().out


def test_mirror_needs_a_hugging_face_login(archived, capsys):
    assert archived.run("mirror", 1, "--yes") == 1
    assert "hf auth login" in capsys.readouterr().err


def test_mirror_of_a_missing_original_is_explained(archived, token, capsys):
    archived.hub.repos.clear()
    assert archived.run("mirror", 1, "--yes") == 1
    assert "export" in capsys.readouterr().err


def test_mirror_never_touches_a_repo_it_did_not_make(archived, token, capsys):
    archived.hub.add("me/owner-tiny", {"mine.txt": b"important"})
    assert archived.run("mirror", 1, "--yes") == 1
    assert "already have" in capsys.readouterr().err
    assert archived.hub.repos["me/owner-tiny"].files == {"mine.txt": b"important"}


def test_a_copy_that_is_not_private_is_reported(archived, token, capsys):
    archived.run("mirror", 1, "--yes")
    archived.hub.repos["me/owner-tiny"].private = False
    assert archived.run("copies", 1) == 1
    assert "not private" in capsys.readouterr().err


def test_restore_from_the_mirror(archived, token, out):
    archived.run("mirror", 1, "--yes")
    lose_telegram(archived)
    del archived.hub.repos["owner/tiny"]
    assert archived.run("restore", 1, out) == 0
    assert restored(out) == archived.files


# ---------------------------------------------------------------- copies

def test_copies_rechecks_and_reports_a_missing_drive(archived, drive, capsys):
    assert archived.run("copies", 1) == 0
    assert "matches" in capsys.readouterr().out
    (drive / "owner_tiny").rename(drive / "unplugged")
    assert archived.run("copies", 1) == 1
    assert "isn't connected" in capsys.readouterr().err
    assert copies()[0]["status"] == "ready"          # an unplugged drive isn't a damaged one


def test_copies_marks_a_changed_file_as_damaged(archived, drive, capsys):
    (drive / "owner_tiny" / "config.json").write_bytes(b'{"a": 2}')
    assert archived.run("copies", 1) == 1
    assert "config.json" in capsys.readouterr().err
    assert copies()[0]["status"] == "damaged"


def test_copies_of_a_model_without_any(archived, capsys):
    assert archived.run("copies", 1) == 0
    assert "export" in capsys.readouterr().out


@pytest.mark.parametrize("repo, name", [
    ("owner/tiny", "owner-tiny"), ("gpt2", "gpt2"), ("a/b--c..d", "a-b-c.d"), ("o/" + "x" * 120, "o-" + "x" * 94)])
def test_mirror_names_are_valid_on_hugging_face(repo, name):
    assert mv_copies.mirror_name(repo) == name

"""Scans, what needs attention, the recovery kit, and connection checks."""
from types import SimpleNamespace

import pytest

import modelvault as mv
import mv_health
import mv_versions
from conftest import CHANNEL
from telethon import types


def look(number=1):
    db = mv.open_db()
    try:
        return mv_health.health_of(db, mv.find_model(db, str(number)))
    finally:
        db.close()


def codes(number=1):
    return [r["code"] for r in look(number)["reasons"]]


def weight_message():
    db = mv.open_db()
    row = db.execute("SELECT message_id FROM parts JOIN files ON files.id=file_id WHERE path LIKE '%.gguf' AND idx=1").fetchone()
    db.close()
    return row[0]


# ---------------------------------------------------------------- scanning

def test_a_scan_finds_a_missing_part_without_downloading_anything(archived, capsys):
    before = list(archived.tg.download_offsets)
    assert archived.run("scan", 1) == 0
    assert look()["last_scan"]["problems"] == 0 and look()["status"] == "stored"
    del archived.tg.messages[weight_message()]
    assert archived.run("scan") == 1
    assert "1 of " in capsys.readouterr().out
    found = look()
    assert found["status"] == "damaged" and found["level"] == "bad"
    assert [(b["idx"], b["problem"]) for b in found["bad_parts"]] == [(1, "missing")]
    assert archived.tg.download_offsets == before


def test_a_scan_never_calls_a_model_verified(archived):
    archived.run("scan", 1)
    assert look()["last_verified"] is None and "never_verified" in codes()


def test_a_repair_clears_the_problems_a_scan_found(archived):
    del archived.tg.messages[weight_message()]
    archived.run("scan", 1)
    archived.run("scan", 1)
    assert len(look()["bad_parts"]) == 1        # found twice, but it is one problem
    assert archived.run("repair", 1, "--yes") == 0
    assert look()["bad_parts"] == []
    assert archived.run("verify", 1) == 0
    assert codes() == ["one_copy", "never_looked_up"]


def interrupt_repair(archived, monkeypatch, capsys):
    """Every part is uploaded again, but the list in the channel still names the old ones."""
    async def interrupted(*_args):
        raise mv.VaultError("interrupted")
    del archived.tg.messages[weight_message()]
    with monkeypatch.context() as patch:
        patch.setattr(mv, "post_manifest", interrupted)
        assert archived.run("repair", 1, "--yes") == 1
    capsys.readouterr()


def test_verify_refuses_an_unfinished_repair(archived, monkeypatch, capsys):
    interrupt_repair(archived, monkeypatch, capsys)
    archived.tg.download_offsets.clear()
    assert archived.run("verify", 1) == 1
    assert "modelvault.py repair 1" in capsys.readouterr().err and archived.tg.download_offsets == []
    assert look()["status"] == "damaged"
    assert archived.run("repair", 1, "--yes") == 0 and archived.run("verify", 1) == 0
    assert look()["status"] == "verified" and look()["level"] != "bad"


def test_health_says_a_repair_is_unfinished(archived, monkeypatch, capsys):
    interrupt_repair(archived, monkeypatch, capsys)
    db = mv.open_db()
    with db:                 # even if something else calls it verified
        db.execute("UPDATE models SET status='verified'")
    db.close()
    assert look()["level"] == "bad" and codes()[0] == "unfinished_repair"


def test_verify_remembers_which_part_changed(archived):
    archived.tg.corrupt(weight_message())
    assert archived.run("verify", 1) == 1
    assert [(b["idx"], b["problem"]) for b in look()["bad_parts"]] == [(1, "changed")]


# ---------------------------------------------------------------- the original

def test_one_failed_check_doesnt_say_the_original_is_gone(archived):
    archived.hub.add("openai-community/gpt2", {"config.json": b"{}"})
    archived.run("check", 1)
    archived.hub.offline = True
    archived.run("check", 1)
    original = look()["original"]
    assert original["state"] == "available" and original["failed"]["state"] == "network_error"


def test_a_missing_original_says_since_when_and_asks_for_a_second_copy(archived):
    archived.hub.add("openai-community/gpt2", {"config.json": b"{}"})
    archived.run("check", 1)
    del archived.hub.repos["owner/tiny"]
    archived.run("check", 1)
    archived.run("check", 1)
    original = look()["original"]
    assert (original["state"], original["times"]) == ("missing_or_private", 2) and original["last_seen"]
    assert "only_copy" in codes()


def test_being_asked_for_a_break_is_not_an_answer_about_the_model(archived, capsys):
    reply = mv.httpx.Response(429, request=mv.httpx.Request("GET", "https://huggingface.co"))
    archived.hub.fail["owner/tiny"] = mv.HfHubHTTPError("slow down", response=reply)
    archived.run("check")
    assert "asked for a break" in capsys.readouterr().out
    assert look()["original"]["state"] == "unknown" and look()["original"]["failed"]["state"] == "rate_limited"


# ---------------------------------------------------------------- several versions

@pytest.fixture
def twice(archived):
    files = {**archived.files, "README.md": b"# tiny, second edition\n", "new.txt": b"new"}
    del files["empty.txt"]
    archived.hub.add("owner/tiny", files, commit="d" * 40, licence="mit")
    assert archived.run("owner/tiny", "--yes") == 0
    return archived


def test_archives_of_one_model_are_listed_together_and_compared(twice, capsys):
    db = mv.open_db()
    a, b = mv.find_model(db, "1"), mv.find_model(db, "2")
    assert [v["commit"][0] for v in mv_versions.of_model(db, a)] == ["c", "d"]
    found = mv_versions.compare(db, a, b)
    db.close()
    assert [f["path"] for f in found["added"]] == ["new.txt"] and [f["path"] for f in found["removed"]] == ["empty.txt"]
    assert [f["path"] for f in found["changed"]] == ["README.md"] and found["same"] == 2
    assert found["facts"] == [{"name": "licence", "was": "apache-2.0", "now": "mit"}]
    assert found["card_changed"] is True and not found["same_revision"]
    assert twice.run("versions", 1) == 0 and twice.run("compare", 1, 2) == 0
    assert "the model card changed" in capsys.readouterr().out


def test_an_older_version_can_be_restored(twice, tmp_path):
    assert twice.run("restore", 1, tmp_path / "old") == 0
    assert (tmp_path / "old" / "owner_tiny" / "README.md").read_bytes() == b"# tiny\n"


# ---------------------------------------------------------------- recovery kit

def test_a_recovery_kit_rebuilds_a_lost_catalogue(twice, tmp_path, capsys):
    assert twice.run("kit", tmp_path / "usb") == 0
    [kit] = (tmp_path / "usb").iterdir()
    assert len(list(kit.glob("*.json"))) == 2 and (kit / "READ ME.txt").exists()
    assert not any(name in p.name for p in kit.iterdir() for name in ("session", "config", "vault.db"))
    mv.DB_FILE.unlink()
    assert twice.run("import", kit) == 0
    assert "Added 2 of 2" in capsys.readouterr().out
    assert twice.run("import", kit) == 0
    assert "Added 0 of 2" in capsys.readouterr().out
    assert twice.run("verify", 2) == 0


def test_a_kit_of_nothing_is_refused(vault, tmp_path):
    assert vault.run("kit", tmp_path / "usb") == 1
    assert not (tmp_path / "usb").exists()


# ---------------------------------------------------------------- connections

def test_status_works_when_nothing_is_set_up(vault):
    mv.CONFIG.unlink()
    found = mv_health.status()
    assert found["telegram"]["state"] == "not_set_up" and found["catalogue"]["ok"] and found["version"]


def test_status_tells_damaged_settings_and_a_missing_login_apart(vault):
    assert mv_health.status()["telegram"]["state"] == "no_login"
    (vault.home / "telegram.session").write_bytes(b"")
    assert mv_health.status()["telegram"]["state"] == "ready"
    mv.CONFIG.write_text("{not json")
    assert mv_health.status()["telegram"]["state"] == "unreadable"


def test_status_reports_a_catalogue_from_a_newer_version(vault):
    db = mv.open_db()
    db.execute("PRAGMA user_version = 99")
    db.close()
    found = mv_health.status()["catalogue"]
    assert not found["ok"] and "newer version" in found["detail"]


@pytest.fixture
def reachable(vault, monkeypatch):
    vault.hub.add("openai-community/gpt2", {"config.json": b"{}"})
    (vault.home / "telegram.session").write_bytes(b"")
    chat = types.Channel(id=1, title="ModelVault", photo=None, date=None, broadcast=True)

    async def get_entity(_self, channel):
        assert channel == CHANNEL
        return chat
    monkeypatch.setattr(type(vault.tg.client()), "get_entity", get_entity, raising=False)
    return SimpleNamespace(vault=vault, chat=chat)


def test_doctor_says_everything_works(reachable, capsys):
    assert reachable.vault.run("doctor") == 0
    assert capsys.readouterr().out.rstrip().endswith("Everything works.")
    assert reachable.vault.tg.messages == {}


def test_doctor_notices_a_public_channel(reachable, capsys):
    reachable.chat.username = "oops"
    assert reachable.vault.run("doctor") == 1
    assert "public" in capsys.readouterr().out


def test_doctor_notices_that_hugging_face_is_down(reachable, capsys):
    reachable.vault.hub.offline = True
    assert reachable.vault.run("doctor") == 1
    assert capsys.readouterr().out.rstrip().endswith("Hugging Face: it isn't answering normally")


# ---------------------------------------------------------------- going back to earlier settings

def test_replaced_settings_can_be_brought_back(vault, capsys):
    mv.save_config({"api_id": 1, "api_hash": "fake", "channel": CHANNEL})
    mv.save_config({"api_id": 1, "api_hash": "fake", "channel": -2})
    assert mv.load_config()["channel"] == -2
    assert vault.run("setup", "--previous") == 0
    assert mv.load_config()["channel"] == CHANNEL
    assert vault.run("setup", "--previous") == 0
    assert mv.load_config()["channel"] == -2


def test_setup_halfway_keeps_the_working_settings(vault):
    mv.save_config({"api_id": 7, "api_hash": "fake"})          # setup saves this before a channel is chosen
    mv.save_config({"api_id": 7, "api_hash": "fake", "channel": -7})
    vault.run("setup", "--previous")
    assert mv.load_config()["channel"] == CHANNEL


def test_there_may_be_no_earlier_settings(vault, capsys):
    assert vault.run("setup", "--previous") == 1
    assert "no earlier" in capsys.readouterr().err

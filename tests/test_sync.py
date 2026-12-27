"""Two computers, one channel: `sync` fills in what the other one stored."""
import json
from types import SimpleNamespace

import pytest

import modelvault as mv
import mv_sync
from conftest import CHANNEL, blob


@pytest.fixture
def other(model, monkeypatch):
    """Switches between two computers that share the channel. Starts on the first."""
    first, second = mv.DB_FILE, model.home / "second.db"

    def switch(to_second):
        monkeypatch.setattr(mv, "DB_FILE", second if to_second else first)
    model.second, model.first = lambda: switch(True), lambda: switch(False)
    return model


def rows():
    db = mv.open_db()
    try:
        return mv.summaries(db)
    finally:
        db.close()


def message_ids(path):
    db = mv.open_db()
    try:
        [f] = db.execute("SELECT * FROM files WHERE path=?", (path,)).fetchall()
        return [p["message_id"] for p in mv.file_parts(db, f["id"])]
    finally:
        db.close()


def post(vault, manifest, caption="MANIFEST owner/x @ cccccccccccc"):
    data = manifest if isinstance(manifest, bytes) else json.dumps(manifest).encode()
    mid = max(vault.tg.messages, default=100) + 1
    vault.tg.messages[mid] = SimpleNamespace(id=mid, name="x.modelvault.json", caption=caption, raw_text=caption,
                                             data=data, document=SimpleNamespace(size=len(data)))
    return mid


def manifests(vault):
    return [m for m in vault.tg.messages.values() if m.raw_text.startswith("MANIFEST ")]


def test_a_model_stored_on_one_pc_appears_and_restores_on_the_other(other, tmp_path, capsys):
    other.run("owner/tiny", "--yes")
    here = rows()
    before = dict(other.tg.messages)
    other.second()
    assert rows() == []
    assert other.run("sync") == 0
    assert "Added 1 model" in capsys.readouterr().out
    [m] = rows()
    assert (m["repo"], m["size"], m["parts"], m["status"]) == ("owner/tiny", here[0]["size"], here[0]["parts"], "stored")
    assert other.tg.messages == before, "sync only reads the channel"
    assert other.run("restore", 1, tmp_path / "out") == 0
    for name, data in other.files.items():
        assert (tmp_path / "out" / "owner_tiny" / name).read_bytes() == data
    assert other.run("verify", 1) == 0


def test_syncing_again_changes_nothing(other, capsys):
    other.run("owner/tiny", "--yes")
    other.run("verify", 1)
    before = rows()
    assert other.run("sync") == 0
    assert rows() == before and before[0]["status"] == "verified"
    assert "Nothing new" in capsys.readouterr().out


def test_an_empty_channel(vault, capsys):
    assert vault.run("sync") == 0
    assert "Nothing new" in capsys.readouterr().out and rows() == []


def test_a_version_added_on_the_other_pc_is_added_here(other, capsys):
    other.hub.add("owner/two", {"a-Q4_K_M.gguf": blob(mv.BLOCK, 5), "a-Q8_0.gguf": blob(2 * mv.BLOCK, 6)})
    other.run("archive", "owner/two", "--pick", "a-Q4_K_M.gguf", "--yes")
    other.run("verify", 1)
    other.second()
    other.run("archive", "owner/two", "--pick", "a-Q8_0.gguf", "--yes")
    # Each PC only knew its own version, so the newest manifest alone would lose one.
    for switch in (other.first, other.second):
        switch()
        capsys.readouterr()
        assert other.run("sync") == 0
        assert "Updated 1 model" in capsys.readouterr().out
        [m] = rows()
        assert sorted(m["weights"]) == [] and m["size"] == 3 * mv.BLOCK and m["status"] == "stored"
        assert other.run("verify", 1) == 0


def test_a_repair_on_the_other_pc_reaches_this_one(other):
    other.run("owner/tiny", "--yes")
    other.second()
    other.run("sync")
    bad = message_ids("tiny-Q4_K_M.gguf")[1]
    other.first()
    other.tg.corrupt(bad)
    assert other.run("repair", 1, "--yes") == 0
    good = message_ids("tiny-Q4_K_M.gguf")
    other.second()
    assert other.run("verify", 1) == 1 and rows()[0]["status"] == "damaged"
    assert other.run("sync") == 0
    assert message_ids("tiny-Q4_K_M.gguf") == good and rows()[0]["status"] == "stored"
    assert other.run("verify", 1) == 0


def test_an_older_manifest_never_undoes_a_repair_here(other, monkeypatch):
    other.run("owner/tiny", "--yes")
    old = message_ids("tiny-Q4_K_M.gguf")
    other.tg.corrupt(old[1])
    other.run("repair", 1, "--yes")
    new = message_ids("tiny-Q4_K_M.gguf")
    del other.tg.messages[manifests(other)[-1].id]      # only the old one is left
    assert other.run("sync") == 0
    assert message_ids("tiny-Q4_K_M.gguf") == new != old


def test_a_half_finished_upload_here_is_completed_by_the_other_pc(other):
    other.tg.offline_from = 9
    assert other.run("owner/tiny", "--yes") == 1
    assert rows()[0]["status"] == "incomplete"
    other.tg.offline_from = None
    other.second()
    other.run("owner/tiny", "--yes")
    good = message_ids("tiny-Q4_K_M.gguf")
    other.first()
    assert other.run("sync") == 0
    assert rows()[0]["status"] == "stored" and message_ids("tiny-Q4_K_M.gguf") == good
    assert other.run("verify", 1) == 0


def test_an_unfinished_model_stays_unfinished_after_an_empty_sync(model):
    model.tg.offline_from = 9
    model.run("owner/tiny", "--yes")
    model.tg.offline_from = None
    assert model.run("sync") == 0
    assert rows()[0]["status"] == "incomplete"


def good_manifest(vault):
    return json.loads(manifests(vault)[-1].data)


def broken(change):
    def make(d):
        change(d)
        return d
    return make


def part(d):
    return next(f for f in d["files"] if f["parts"])["parts"][0]


@pytest.mark.parametrize("change", [
    lambda d: d.update(modelvault=2),
    lambda d: d.update(repo=".."),
    lambda d: d.update(repo="../../x"),
    lambda d: d.update(repo="a/.."),
    lambda d: d.update(repo="a/b\\c"),
    lambda d: d.update(repo=7),
    lambda d: d.update(commit="main"),
    lambda d: d.update(channel=-5),
    lambda d: d.update(license=["x"]),
    lambda d: d.update(created=None),
    lambda d: d.update(files=[]),
    lambda d: d.update(files="x"),
    lambda d: d["files"][0].update(path="../evil.exe"),
    lambda d: d["files"][0].update(path="C:\\evil.exe"),
    lambda d: d["files"][0].update(path=""),
    lambda d: d["files"].append(d["files"][0]),
    lambda d: d["files"][0].update(size=-1),
    lambda d: d["files"][0].update(size=True),
    lambda d: d["files"][0].update(part_size=0),
    lambda d: d["files"][0].update(sha256=None, git_sha1=None),
    lambda d: d["files"][0].update(sha256="zz"),
    lambda d: part(d).update(message_id="1"),
    lambda d: part(d).update(message_id=0),
    lambda d: part(d).update(offset=5),
    lambda d: part(d).update(sha256="0"),
    lambda d: next(f for f in d["files"] if f["parts"])["parts"].pop(),
    lambda d: d.pop("repo"),
])
def test_a_manifest_that_is_not_right_is_skipped(archived, change, capsys):
    bad = good_manifest(archived)
    change(bad)
    archived.tg.messages.clear()
    post(archived, bad)
    mv.DB_FILE.unlink()
    assert archived.run("sync") == 0
    assert rows() == [] and "1 manifest" in capsys.readouterr().out


@pytest.mark.parametrize("data", [b"", b"not json", b"[]", b"\xff\xfe", b"[" * 100_000])
def test_a_file_that_is_no_manifest_is_skipped(archived, data):
    mv.DB_FILE.unlink()
    post(archived, data)
    assert archived.run("sync") == 0
    assert [m["repo"] for m in rows()] == ["owner/tiny"], "the good one still counts"


def test_a_huge_file_is_not_downloaded(archived, monkeypatch):
    mv.DB_FILE.unlink()
    mid = post(archived, b"x")
    archived.tg.messages[mid].document.size = mv_sync.LARGEST + 1
    archived.tg.download_offsets.clear()
    assert archived.run("sync") == 0
    assert len(archived.tg.download_offsets) == 1


def test_ordinary_messages_are_ignored(archived, capsys):
    text = "Is the MANIFEST there?"
    archived.tg.messages[900] = SimpleNamespace(id=900, name="", caption=text, raw_text=text, data=b"", document=None)
    archived.tg.messages[901] = SimpleNamespace(id=901, name="", caption="MANIFEST x", raw_text="MANIFEST x", data=b"",
                                                document=None)
    assert archived.run("sync") == 0
    assert "skipped" not in capsys.readouterr().out


def test_a_manifest_cannot_change_a_known_hash(archived):
    """The version id fixes the contents, so a different hash for the same version is a lie."""
    bad = good_manifest(archived)
    for f in bad["files"]:
        if f["sha256"]:
            f["sha256"] = "0" * 64
            f["parts"][0]["message_id"] = 5
    before = message_ids("tiny-Q4_K_M.gguf")
    post(archived, bad)
    assert archived.run("sync") == 0
    assert message_ids("tiny-Q4_K_M.gguf") == before
    assert archived.run("verify", 1) == 0


def test_a_bot_login_gets_a_clear_answer(archived, monkeypatch, capsys):
    from telethon import errors

    class Bot(type(archived.tg.client())):
        async def iter_messages(self, *_args, **_kw):
            raise errors.BotMethodInvalidError(None)
            yield
    async def connect(_cfg):
        return Bot(archived.tg)
    monkeypatch.setattr(mv, "connect", connect)
    assert archived.run("sync") == 1
    said = capsys.readouterr().err
    assert "bot" in said and "import" in said


def test_history_says_where_it_came_from(other, capsys):
    other.run("owner/tiny", "--yes")
    other.second()
    other.run("sync")
    capsys.readouterr()
    assert other.run("history", 1) == 0
    assert "found in the channel" in capsys.readouterr().out
    assert CHANNEL == good_manifest(other)["channel"]

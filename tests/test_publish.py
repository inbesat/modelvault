"""Publishing a stored model to a public GitHub repo, and taking it down again. GitHub is a fake here."""
import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from telethon import errors

import modelvault as mv
import mv_publish
import mv_web
from conftest import blob
from fake_github import KEY, REPO

HERE = Path(__file__).parent


@pytest.fixture
def ready(archived):
    mv_publish.save_settings(REPO, KEY)
    return archived


def only(rows):
    [row] = rows
    return row


def rebuilt(github, entry):
    """Every file a visitor gets by downloading the parts and joining them."""
    assets = github.public(entry["id"])
    return {f["path"]: b"".join(assets[p["name"]] for p in f["parts"]) for f in entry["files"]}


# ---------------------------------------------------------------- publishing

def test_a_published_model_is_byte_for_byte_the_same(ready, capsys):
    assert ready.run("publish", "1", "--yes") == 0
    entry = only(ready.github.listed)
    assert rebuilt(ready.github, entry) == ready.files
    for f in entry["files"]:
        assert f["sha256"] == hashlib.sha256(ready.files[f["path"]]).hexdigest()
        assert f["size"] == len(ready.files[f["path"]])
    assert entry["repo"] == "owner/tiny" and entry["commit"] == "c" * 40 and entry["license"] == "apache-2.0"
    assert entry["sources"] == [f"https://github.com/{REPO}/releases/download/{entry['id']}/"]
    weights = only([f for f in entry["files"] if f["path"].endswith(".gguf")])
    assert [p["name"] for p in weights["parts"]] == [f"tiny-Q4_K_M.gguf.part{i:03d}" for i in (1, 2, 3, 4)]
    assert only([f for f in entry["files"] if f["path"] == "empty.txt"])["parts"] == []
    assert "public" in capsys.readouterr().out


def test_nothing_private_reaches_the_public_repo(ready):
    ready.run("publish", "1", "--yes")
    text = ready.github.files["models.json"].decode() + json.dumps(ready.github.commits)
    sent = "".join(str(r.url) + (r.content.decode("latin-1") if "uploads" not in r.url.host else "")
                   for r in ready.github.requests)
    archive = mv.open_db().execute("SELECT archive_id FROM archive_snapshots").fetchone()[0]
    for secret in ("-1001", "message_id", archive, "elegram", "odel" + "Vault", KEY, str(ready.home)):
        assert secret not in text and secret not in sent, secret


def test_commits_hide_the_accounts_email_address(ready):
    ready.run("publish", "1", "--yes")
    for commit in ready.github.commits:
        assert commit["author"] == commit["committer"] == {"name": "someone", "email": "someone@users.noreply.github.com"}


def test_the_key_only_goes_to_github(ready):
    ready.hub.requests.clear()
    ready.run("publish", "1", "--yes")
    assert {r.url.host for r in ready.github.requests} == {"api.github.com", "uploads.github.com"}
    assert not any("github_pat" in str(r.headers) for r in ready.hub.requests)


def test_it_asks_first_and_no_changes_nothing(ready, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "")
    assert ready.run("publish", "1") == 0
    assert len(asked) == 1 and not ready.github.releases and not ready.github.files
    out = capsys.readouterr().out
    assert "apache-2.0" in out and REPO in out and "Nothing was published" in out


def test_an_interrupted_publish_isnt_public_and_continues(ready):
    ready.tg.cut_downloads = [None, None, None, None] + [0] * 50
    real = ready.tg.cut_downloads
    assert ready.run("publish", "1", "--yes") == 1
    release = only(ready.github.releases.values())
    assert release["draft"] and ready.github.listed == []
    done = {a["name"] for a in release["assets"].values()}
    assert done
    real.clear()
    before = len([r for r in ready.github.requests if r.url.host == "uploads.github.com"])
    assert ready.run("publish", "1", "--yes") == 0
    uploads = [r.url.params["name"] for r in ready.github.requests if r.url.host == "uploads.github.com"][before:]
    assert not done & set(uploads)
    assert rebuilt(ready.github, only(ready.github.listed)) == ready.files
    assert len(ready.github.releases) == 1


def test_a_short_telegram_break_doesnt_restart_the_part(ready, capsys):
    ready.tg.cut_downloads = [None, None, 2]
    ready.tg.download_offsets.clear()
    assert ready.run("publish", "1", "--yes") == 0
    assert 2 * mv.BLOCK in ready.tg.download_offsets
    assert rebuilt(ready.github, only(ready.github.listed)) == ready.files
    out = capsys.readouterr().out
    assert "Telegram was slow once, retried, nothing lost." in out


def test_hidden_telegram_timeouts_are_summarized_once(ready, monkeypatch, capsys):
    real, waits = mv.read_part, [2]      # Telethon retries these itself, so nothing here ever sees an error

    async def slow(*args, **kwargs):
        for _ in range(waits.pop() if waits else 0):
            logging.getLogger("telethon.client.users").warning(
                "Telegram is having internal issues %s: %s", "TimedoutError", "Timeout while fetching data")
        async for data in real(*args, **kwargs):
            yield data
    monkeypatch.setattr(mv, "read_part", slow)
    assert ready.run("publish", "1", "--yes") == 0
    said = capsys.readouterr()
    assert "internal issues" not in said.out + said.err
    assert said.out.count("Telegram was slow 2 times, retried, nothing lost.") == 1


def test_publishing_carries_on_after_telethon_gives_up(ready, monkeypatch, capsys):
    real, failures = mv.read_part, [1]

    async def gives_up(*args, **kwargs):
        if failures:
            failures.pop()
            raise errors.TimedOutError(None, "Timeout")
        async for data in real(*args, **kwargs):
            yield data
    monkeypatch.setattr(mv, "read_part", gives_up)
    assert ready.run("publish", "1", "--yes") == 0
    assert rebuilt(ready.github, only(ready.github.listed)) == ready.files


@pytest.mark.parametrize("trouble", ["cut_uploads", "lost_answers", "spoil_uploads", "no_digest"])
def test_upload_trouble_never_leaves_a_bad_file(ready, trouble):
    setattr(ready.github, trouble, 2)
    assert ready.run("publish", "1", "--yes") == 0
    assert rebuilt(ready.github, only(ready.github.listed)) == ready.files


def test_a_file_github_keeps_damaging_is_never_published(ready, capsys):
    ready.github.spoil_uploads = 1000
    assert ready.run("publish", "1", "--yes") == 1
    assert ready.github.listed == [] and only(ready.github.releases.values())["draft"]
    assert "checksum" in capsys.readouterr().err


def test_a_damaged_archive_is_never_published(ready, capsys):
    ready.tg.corrupt(only([m.id for m in ready.tg.messages.values() if m.name.endswith("part002")]))
    assert ready.run("publish", "1", "--yes") == 1
    assert ready.github.listed == []
    assert "repair 1" in capsys.readouterr().err


def test_publishing_twice_does_nothing_new(ready, capsys):
    ready.run("publish", "1", "--yes")
    count = len(ready.github.requests)
    assert ready.run("publish", "1", "--yes") == 0
    assert all(r.method == "GET" for r in ready.github.requests[count:])
    assert "already" in capsys.readouterr().out


def test_it_finishes_when_only_the_list_was_missing(ready):
    ready.run("publish", "1", "--yes")
    ready.github.files["models.json"] = b'{"version": 1, "models": []}'
    assert ready.run("publish", "1", "--yes") == 0
    assert rebuilt(ready.github, only(ready.github.listed)) == ready.files and len(ready.github.releases) == 1


def test_two_pcs_can_publish_at_the_same_time(ready):
    other = {"id": "other-model-123", "repo": "a/b"}

    def other_pc():
        ready.github.files["models.json"] = json.dumps({"version": 1, "models": [other]}).encode()
    ready.github.files["models.json"] = b'{"version": 1, "models": []}'
    ready.github.beaten = other_pc
    assert ready.run("publish", "1", "--yes") == 0
    assert [m["repo"] for m in ready.github.listed] == ["owner/tiny", "a/b"]


def test_a_list_someone_broke_is_left_alone(ready, capsys):
    ready.github.files["models.json"] = b"oops"
    assert ready.run("publish", "1", "--yes") == 1
    assert ready.github.files["models.json"] == b"oops" and not ready.github.releases
    assert "models.json" in capsys.readouterr().err


def test_a_long_list_still_works(ready):
    many = [{"id": f"m{i}", "repo": "a/b", "note": "x" * 1000} for i in range(1200)]
    ready.github.files["models.json"] = json.dumps({"version": 1, "models": many}).encode()
    assert ready.run("publish", "1", "--yes") == 0
    assert len(ready.github.listed) == 1201


# ---------------------------------------------------------------- what may be published

@pytest.mark.parametrize("licence", [None, "llama3.1", "gemma", "cc-by-nc-4.0", "other", "unknown"])
def test_only_licences_that_clearly_allow_sharing(vault, licence, capsys):
    vault.hub.add("owner/tiny", {"a.gguf": blob(50)}, licence=licence)
    vault.run("owner/tiny", "--yes")
    mv_publish.save_settings(REPO, KEY)
    assert vault.run("publish", "1", "--yes") == 1
    assert vault.github.requests == []
    assert "licence" in capsys.readouterr().err


def test_gated_models_are_never_published(ready, capsys):
    ready.hub.repos["owner/tiny"].gated = "auto"
    assert ready.run("publish", "1", "--yes") == 1
    assert not ready.github.releases and "gated" in capsys.readouterr().err


def test_a_model_that_was_gated_when_stored_stays_private(ready, capsys):
    db = mv.open_db()
    with db:
        db.execute("UPDATE archive_snapshots SET gated=1")
    db.close()
    del ready.hub.repos["owner/tiny"]
    ready.hub.add("openai-community/gpt2", {})
    assert ready.run("publish", "1", "--yes") == 1
    assert "gated" in capsys.readouterr().err


def test_a_model_that_is_gone_can_be_published_and_says_so(ready, capsys):
    del ready.hub.repos["owner/tiny"]
    ready.hub.add("openai-community/gpt2", {})
    assert ready.run("publish", "1", "--yes") == 0
    assert "gone or private" in capsys.readouterr().out


def test_no_publishing_while_hugging_face_cant_be_asked(ready, capsys):
    ready.hub.offline = True
    assert ready.run("publish", "1", "--yes") == 1
    assert not ready.github.releases and "Hugging Face" in capsys.readouterr().err


def test_a_model_hugging_face_disabled_isnt_published(ready, capsys):
    from huggingface_hub.errors import DisabledRepoError
    reply = mv.httpx.Response(403, request=mv.httpx.Request("GET", "https://huggingface.co"))
    ready.hub.fail["owner/tiny"] = DisabledRepoError("disabled", response=reply)
    assert ready.run("publish", "1", "--yes") == 1
    assert "disabled" in capsys.readouterr().err


def test_an_unfinished_archive_isnt_published(model, capsys):
    model.tg.offline_from = 4
    model.run("owner/tiny", "--yes")
    mv_publish.save_settings(REPO, KEY)
    assert model.run("publish", "1", "--yes") == 1
    assert "isn't finished" in capsys.readouterr().err and not model.github.requests


@pytest.mark.parametrize("name", ["a'; rm -rf ~.gguf", "a\u2019b.gguf", "../up.gguf", "a$(x).gguf", "-rf/x.gguf", "x/../../y"])
def test_names_that_could_harm_a_visitor_are_refused(name):
    with pytest.raises(mv.VaultError):
        mv_publish.asset_names([name])


def test_file_names_github_would_change_get_safe_unique_ones():
    names = mv_publish.asset_names([".gitattributes", "onnx/model.onnx", "onnx_model.onnx", "a b.gguf", "Model.gguf", "model.gguf"])
    assert len({n.lower() for n in names.values()}) == 6
    assert names["Model.gguf"] == "Model.gguf" and not names[".gitattributes"].startswith(".")


# ---------------------------------------------------------------- GitHub says no

def test_without_a_key_it_says_what_to_run(archived, capsys):
    assert archived.run("publish", "1", "--yes") == 1
    assert "setup --github" in capsys.readouterr().err


def test_an_old_key_is_explained_and_never_printed(ready, capsys):
    ready.github.key = "another"
    assert ready.run("publish", "1", "--yes") == 1
    both = "".join(capsys.readouterr())
    assert "expired" in both and KEY not in both


def test_short_breaks_are_waited_for_and_long_ones_reported(ready, capsys):
    ready.github.limits = [{"retry-after": "30"}]
    assert ready.run("publish", "1", "--yes") == 0
    ready.run("unpublish", "1", "--yes")
    ready.github.limits = [{"retry-after": "1800"}]
    capsys.readouterr()
    assert ready.run("publish", "1", "--yes") == 1
    assert "30 minutes" in capsys.readouterr().err


def test_a_private_repo_is_refused(ready, capsys):
    ready.github.private = True
    assert ready.run("publish", "1", "--yes") == 1
    assert "private" in capsys.readouterr().err and not ready.github.releases


def test_no_internet_is_explained(ready, capsys):
    ready.github.offline = True
    assert ready.run("publish", "1", "--yes") == 1
    assert "GitHub" in capsys.readouterr().err


# ---------------------------------------------------------------- the key on this computer

def test_the_key_is_saved_encrypted(vault):
    mv_publish.save_settings(REPO, KEY)
    text = (vault.home / "github.json").read_text("utf-8")
    assert mv_publish.load_settings() == {"repo": REPO, "key": KEY}
    if os.name == "nt":
        assert KEY not in text


def test_a_key_from_another_computer_is_explained(vault):
    (vault.home / "github.json").write_text(json.dumps({"repo": REPO, "key": "dpapi:AAAA"}), "utf-8")
    with pytest.raises(mv.VaultError, match="setup --github"):
        mv_publish.load_settings()


# ---------------------------------------------------------------- taking it down

def test_unpublish_removes_every_trace(ready, capsys):
    ready.run("publish", "1", "--yes")
    assert ready.run("unpublish", "1", "--yes") == 0
    assert ready.github.listed == [] and not ready.github.releases and not ready.github.tags
    assert ready.run("verify", "1") == 0        # the private archive is untouched


def test_unpublish_asks_first(ready, monkeypatch):
    ready.run("publish", "1", "--yes")
    monkeypatch.setattr("builtins.input", lambda _text: "n")
    assert ready.run("unpublish", "1") == 0
    assert len(ready.github.listed) == 1 and ready.github.releases


def test_unpublish_clears_a_half_finished_publish(ready):
    ready.github.spoil_uploads = 1000
    ready.run("publish", "1", "--yes")
    assert ready.github.releases
    assert ready.run("unpublish", "1", "--yes") == 0
    assert not ready.github.releases


def test_unpublish_a_model_only_the_other_pc_has(ready):
    ready.run("publish", "1", "--yes")
    name = only(ready.github.listed)["id"]
    mv.DB_FILE.unlink()          # as if this PC had never stored it
    assert ready.run("unpublish", name, "--yes") == 0
    assert ready.github.listed == [] and not ready.github.releases


def test_unpublish_leaves_other_releases_alone(ready, capsys):
    ready.github.releases[99] = {"id": 99, "tag": "v1-mine", "draft": False, "assets": {}}
    assert ready.run("unpublish", "1", "--yes") == 1
    assert ready.run("unpublish", "v1-mine", "--yes") == 1
    assert 99 in ready.github.releases and "isn't public" in capsys.readouterr().err


def test_published_lists_what_is_public(ready, capsys):
    assert ready.run("published") == 0
    assert "Nothing is public" in capsys.readouterr().out
    ready.run("publish", "1", "--yes")
    capsys.readouterr()
    assert ready.run("published") == 0
    out = capsys.readouterr().out
    assert "owner/tiny" in out and "number 1 here" in out


# ---------------------------------------------------------------- cost

def test_publishing_stays_under_the_memory_limit_and_off_the_disk(tmp_path):
    report = tmp_path / "report.json"
    env = os.environ | {"MODELVAULT_HOME": str(tmp_path / "home"),
                        "PYTHONPATH": os.pathsep.join([str(HERE.parent), str(HERE)])}
    subprocess.run([sys.executable, str(HERE / "publish_probe.py"), "400", str(report)],
                   env=env, check=True, capture_output=True, timeout=120)
    cost = json.loads(report.read_text("utf-8"))
    print(cost)
    assert cost["codes"] == [0, 0] and cost["received"] >= 400_000_000 and cost["chunked"] is False
    assert cost["peak"] < 200_000_000
    assert cost["written"] < 2_000_000


# ---------------------------------------------------------------- the category next to a public model

def lists_saved(github):
    return [r for r in github.requests if r.method == "PUT"]


def test_a_model_is_published_with_its_category(ready):
    assert ready.run("category", "1", "coding", "--uncensored") == 0
    assert ready.run("publish", "1", "--yes") == 0
    about = only(ready.github.listed)["about"]
    assert about["category"] == "coding" and about["uncensored"] is True


def forget_category():
    """Like a model stored before there were categories."""
    db = mv.open_db()
    with db:
        db.execute("DELETE FROM categories")
    db.close()


def test_a_model_nobody_sorted_is_published_without_a_category(ready):
    forget_category()
    assert ready.run("publish", "1", "--yes") == 0
    assert not {"category", "uncensored"} & only(ready.github.listed).get("about", {}).keys()


def test_changing_the_category_updates_the_public_list_and_nothing_else(ready, capsys):
    ready.run("publish", "1", "--yes")
    before, files = only(ready.github.listed), ready.github.public(only(ready.github.listed)["id"])
    ready.github.requests.clear()
    assert ready.run("category", "1", "chat", "--uncensored") == 0
    now = only(ready.github.listed)
    assert now["about"] == {**before.get("about", {}), "category": "chat", "uncensored": True}
    assert {**now, "about": 0} == {**before, "about": 0} and ready.github.public(now["id"]) == files
    assert "download site" in capsys.readouterr().out
    assert not [r for r in ready.github.requests if r.url.host == "uploads.github.com" or r.method in ("POST", "DELETE", "PATCH")]
    assert ready.run("category", "1", "vision", "--no-uncensored") == 0
    about = only(ready.github.listed)["about"]
    assert about["category"] == "vision" and "uncensored" not in about


def test_sync_sorts_models_that_were_public_before_and_only_writes_changes(ready):
    forget_category()
    ready.run("publish", "1", "--yes")
    ready.github.offline = True
    assert ready.run("category", "1", "audio") == 0, "a problem at GitHub never undoes the choice"
    ready.github.offline = False
    assert "category" not in only(ready.github.listed).get("about", {})
    ready.github.requests.clear()
    assert ready.run("sync") == 0 and only(ready.github.listed)["about"]["category"] == "audio"
    assert len(lists_saved(ready.github)) == 1
    assert ready.run("sync") == 0 and len(lists_saved(ready.github)) == 1


def test_sorting_leaves_models_alone_that_this_pc_doesnt_know(ready):
    ready.run("publish", "1", "--yes")
    doc = json.loads(ready.github.files["models.json"])
    other = {**doc["models"][0], "id": "other-1", "repo": "other/model", "about": {"category": "vision"}}
    ready.github.files["models.json"] = json.dumps({**doc, "models": [other, *doc["models"]]}).encode()
    assert ready.run("category", "1", "chat") == 0
    assert ready.github.listed[0] == other and ready.github.listed[1]["about"]["category"] == "chat"


def test_sorting_two_models_at_once_from_two_pcs_keeps_both(ready):
    ready.run("publish", "1", "--yes")
    added = {**only(ready.github.listed), "id": "other-1", "repo": "other/model"}

    def other_pc():
        doc = json.loads(ready.github.files["models.json"])
        ready.github.files["models.json"] = json.dumps({**doc, "models": [added, *doc["models"]]}).encode()
    ready.github.beaten = other_pc
    assert ready.run("category", "1", "chat") == 0
    assert ready.github.listed[0] == added and ready.github.listed[1]["about"]["category"] == "chat"


def test_an_unreadable_storage_group_never_spreads_an_old_category(ready):
    assert ready.run("group", "--yes") == 0 and ready.run("category", "1", "chat") == 0
    ready.run("publish", "1", "--yes")
    doc = json.loads(ready.github.files["models.json"])
    doc["models"][0]["about"]["category"] = "vision"       # the other PC chose this, and its message can't be read now
    ready.github.files["models.json"] = json.dumps(doc).encode()
    ready.tg.gone = tuple(ready.tg.groups)
    ready.tg.groups.clear()
    assert ready.run("sync") == 0 and only(ready.github.listed)["about"]["category"] == "vision"


def test_without_publishing_a_category_never_asks_github(archived):
    assert archived.run("category", "1", "chat") == 0 and archived.run("sync") == 0
    assert archived.github.requests == []


def test_the_page_sends_a_changed_category_when_publishing_is_set_up(archived):
    assert mv_web.post_category({"id": 1, "category": "chat"}) is False
    mv_publish.save_settings(REPO, KEY)
    assert mv_web.post_category({"id": 1, "category": "coding"}) is True

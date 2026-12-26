import httpx2
import pytest

import modelvault as mv
from conftest import blob
from huggingface_hub.errors import DisabledRepoError, GatedRepoError, HfHubHTTPError

WEIGHTS = "tiny-Q4_K_M.gguf"


def results(repo="owner/tiny"):
    db = mv.open_db()
    rows = [r["kind"] for r in db.execute("SELECT kind FROM events JOIN models ON models.id=model_id "
                                          "WHERE repo=? ORDER BY events.id", (repo,))]
    db.close()
    return [r for r in rows if r in ("live", "changed", "gone", "unknown")]


def status():
    db = mv.open_db()
    row = db.execute("SELECT status FROM models WHERE id=1").fetchone()
    db.close()
    return row["status"]


def weight_parts():
    db = mv.open_db()
    rows = db.execute("SELECT p.* FROM parts p JOIN files f ON f.id=file_id WHERE path=? ORDER BY idx",
                      (WEIGHTS,)).fetchall()
    db.close()
    return rows


@pytest.fixture
def watched(archived):
    archived.hub.add("openai-community/gpt2", {"config.json": b"{}"})   # used to tell "gone" from "offline"
    return archived


def reply(code):
    return httpx2.Response(code, request=httpx2.Request("GET", "https://huggingface.co/api"))


def test_an_untouched_model_is_live(watched, capsys):
    assert watched.run("check") == 0
    assert results() == ["live"]
    assert "live" in capsys.readouterr().out


def test_a_new_version_is_changed(watched):
    watched.hub.repos["owner/tiny"].commit = "d" * 40
    assert watched.run("check", 1) == 0
    assert results() == ["changed"]


def test_a_missing_repo_is_gone_or_private(watched, capsys):
    del watched.hub.repos["owner/tiny"]
    watched.run("check")
    assert results() == ["gone"]
    assert "gone or private" in capsys.readouterr().out


def test_a_repo_disabled_by_hugging_face_is_gone(watched):
    watched.hub.fail["owner/tiny"] = DisabledRepoError("disabled", response=reply(403))
    watched.run("check")
    assert results() == ["gone"]


@pytest.mark.parametrize("error", [
    httpx2.ConnectError("no internet"), httpx2.ReadTimeout("slow"), ConnectionError("reset"),
    HfHubHTTPError("busy", response=reply(503)), HfHubHTTPError("limit", response=reply(429)),
    HfHubHTTPError("bad token", response=reply(401)), ValueError("not JSON"),
])
def test_a_network_failure_is_unknown_never_gone(watched, error):
    watched.hub.fail["owner/tiny"] = error
    watched.run("check")
    assert results() == ["unknown"]


def test_everything_missing_at_once_is_not_believed(watched):
    """A hotel login page can answer 'not found' for every address."""
    watched.hub.repos.clear()
    watched.run("check")
    assert results() == ["unknown"]


def test_a_newly_gated_model_still_exists(watched):
    watched.hub.fail["owner/tiny"] = GatedRepoError("gated", response=reply(403))
    watched.run("check")
    assert results() == ["live"]


def test_check_covers_every_finished_model_and_uploads_nothing(watched):
    watched.hub.add("owner/two", {"b.gguf": blob(100)})
    watched.run("owner/two", "--yes")
    before = dict(watched.tg.messages)
    watched.run("check")
    assert results() == results("owner/two") == ["live"]
    assert watched.tg.messages == before


def test_history_shows_the_timeline(watched, capsys):
    watched.run("verify", 1)
    watched.run("check")
    watched.run("check")
    del watched.hub.repos["owner/tiny"]
    watched.run("check")
    capsys.readouterr()
    assert watched.run("history", 1) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("  20")]
    assert [next(w for w in ("archived", "verified", "live", "gone") if w in line) for line in lines] == \
        ["archived", "verified", "live", "gone"]
    assert "2 checks" in lines[2]


def test_list_shows_when_the_original_is_gone(watched, capsys):
    del watched.hub.repos["owner/tiny"]
    watched.run("check")
    capsys.readouterr()
    watched.run("list")
    assert "gone or private" in capsys.readouterr().out


def test_a_corrupted_part_is_found_repaired_and_verified(archived, capsys):
    before = weight_parts()
    archived.tg.corrupt(before[1]["message_id"])
    assert archived.run("verify", 1) == 1
    archived.hub.requests.clear()
    assert archived.run("repair", 1, "--yes") == 0
    after = weight_parts()
    assert [a["message_id"] == b["message_id"] for a, b in zip(after, before)] == [True, False, True, True]
    assert status() == "stored"
    assert archived.run("verify", 1) == 0
    assert status() == "verified"
    [request] = archived.hub.requests
    assert request.headers["range"] == f"bytes={mv.PART_SIZE}-{2 * mv.PART_SIZE - 1}"
    assert "c" * 40 in str(request.url)


def test_several_parts_missing_and_corrupted_are_repaired_together(archived):
    parts = weight_parts()
    del archived.tg.messages[parts[0]["message_id"]]
    archived.tg.corrupt(parts[3]["message_id"])
    assert archived.run("repair", 1, "--yes") == 0
    assert archived.run("verify", 1) == 0


def test_repair_leaves_the_damaged_message_alone(archived):
    bad = weight_parts()[1]["message_id"]
    archived.tg.corrupt(bad)
    archived.run("repair", 1, "--yes")
    assert bad in archived.tg.messages


def test_repair_posts_a_manifest_that_points_at_the_new_parts(archived):
    archived.tg.corrupt(weight_parts()[1]["message_id"])
    archived.run("repair", 1, "--yes")
    mv.DB_FILE.unlink()
    assert archived.run("import", next((archived.home / "manifests").iterdir())) == 0
    assert archived.run("verify", 1) == 0


def test_repair_asks_first(archived, monkeypatch):
    archived.tg.corrupt(weight_parts()[1]["message_id"])
    before = weight_parts()
    count = len(archived.tg.messages)
    monkeypatch.setattr("builtins.input", lambda _p: "n")
    archived.run("repair", 1)
    assert weight_parts() == before and len(archived.tg.messages) == count
    assert status() == "damaged"


def test_repair_of_a_healthy_model_uploads_nothing(archived, capsys):
    count = len(archived.tg.messages)
    assert archived.run("repair", 1, "--yes") == 0
    assert "Nothing needs repairing" in capsys.readouterr().out
    assert len(archived.tg.messages) == count


def test_repair_refuses_content_that_is_not_the_archived_version(archived, capsys):
    before = weight_parts()
    archived.tg.corrupt(before[1]["message_id"])
    archived.files[WEIGHTS] = blob(10 * mv.BLOCK + 12345, seed=9)
    count = len(archived.tg.messages)
    assert archived.run("repair", 1, "--yes") == 1
    assert "isn't the archived version" in capsys.readouterr().err
    assert weight_parts() == before and len(archived.tg.messages) == count
    assert status() == "damaged"


def test_repair_without_an_original_is_explained(archived, capsys):
    archived.tg.corrupt(weight_parts()[1]["message_id"])
    archived.hub.repos.clear()
    assert archived.run("repair", 1, "--yes") == 1
    assert "no longer on Hugging Face" in capsys.readouterr().err
    assert status() == "damaged"


def test_repair_of_an_unfinished_archive_points_to_the_link(model, capsys):
    model.tg.offline_from = 9
    model.run("owner/tiny", "--yes")
    assert model.run("repair", 1) == 1
    assert "same link" in capsys.readouterr().err


def test_progress_fits_a_narrow_window(vault, monkeypatch, capsys):
    monkeypatch.setattr(mv.shutil, "get_terminal_size", lambda *_: mv.os.terminal_size((50, 20)))
    bar = mv.Progress(1000, "Downloading")
    bar.add(1000)
    assert max(len(part) for part in capsys.readouterr().out.split("\r")) < 50


def test_checking_one_model_ends_with_a_plain_sentence(watched, capsys):
    watched.run("check", 1)
    assert capsys.readouterr().out.splitlines()[-1] == "The original is still online and unchanged."
    del watched.hub.repos["owner/tiny"]
    watched.run("check", 1)
    assert "is gone or private" in capsys.readouterr().out.splitlines()[-1]

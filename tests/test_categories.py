"""Which shelf a model belongs on: the guess, saving it, and changing it."""
import json
import re
import sqlite3
from pathlib import Path

import pytest

import modelvault as mv
import mv_categories
import mv_web

T1, T2 = "2026-12-29T10:00:00+00:00", "2026-12-29T11:00:00+00:00"


def db_rows(work):
    db = mv.open_db()
    try:
        return work(db)
    finally:
        db.close()


def saved(repo="owner/tiny"):
    return db_rows(lambda db: mv_categories.get(db, repo))


@pytest.mark.parametrize("repo, task, tags, expected", [
    ("Qwen/Qwen3-8B", "text-generation", (), ("chat", False)),
    ("Qwen/Qwen2.5-Coder-7B-Instruct", "text-generation", (), ("coding", False)),
    ("bigcode/starcoder2-15b", "text-generation", ("code",), ("coding", False)),
    ("mistralai/Codestral-22B-v0.1", None, (), ("coding", False)),
    ("some/encoder-decoder", None, (), (None, False)),                       # "coder" inside a word isn't coding
    ("google/gemma-3-4b-it", "image-text-to-text", (), ("chat", False)),      # chat models that can also see
    ("Qwen/Qwen2.5-VL-7B-Instruct", "image-text-to-text", (), ("vision", False)),
    ("microsoft/resnet-50", "image-classification", (), ("vision", False)),
    ("black-forest-labs/FLUX.1-dev", "text-to-image", (), ("image", False)),
    ("Wan-AI/Wan2.2-T2V", "text-to-video", (), ("image", False)),
    ("openai/whisper-large-v3", "automatic-speech-recognition", (), ("audio", False)),
    ("BAAI/bge-m3", "sentence-similarity", (), ("embeddings", False)),
    ("huihui-ai/Qwen3-8B-abliterated", "text-generation", (), ("chat", True)),
    ("x/Coder-Uncensored", "text-generation", (), ("coding", True)),
    ("x/plain", "text-generation", ("uncensored",), ("chat", True)),
    ("p-e-w/gpt-oss-20b-heretic", None, (), (None, True)),
    ("x/unknown", None, (), (None, False)),
    ("x/odd", "robotics", (), (None, False)),
])
def test_the_guess(repo, task, tags, expected):
    assert mv_categories.suggest(repo, task, tags) == expected


def test_odd_answers_from_hugging_face_are_ignored():
    assert mv_categories.suggest("x/y", ["text-generation"], [None, 5, {"a": 1}]) == (None, False)
    assert mv_categories.suggest("x/y", None, None) == (None, False)


def test_every_guess_has_a_name_and_the_files_of_uncensored_models_go_together():
    assert set(mv_categories.TASKS.values()) <= set(mv_categories.NAMES)
    assert mv_categories.shelf("coding", False) == "coding"
    assert mv_categories.shelf("coding", True) == "uncensored"
    assert mv_categories.shelf(None, False) == "other"


def test_storing_saves_the_category(model):
    assert model.run("owner/tiny", "--yes", "--category", "coding", "--uncensored") == 0
    assert (saved()["category"], saved()["uncensored"]) == ("coding", True)


def test_storing_without_a_choice_uses_the_guess_and_then_other(model):
    model.hub.repos["owner/tiny"].about = {"pipeline_tag": "text-generation"}
    model.run("owner/tiny", "--yes")
    assert saved()["category"] == "chat"
    model.hub.add("owner/mystery", {"a.gguf": b"x" * 1000})
    model.run("owner/mystery", "--yes")
    assert saved("owner/mystery")["category"] == "other"


def test_the_guess_uses_the_tags_too(model):
    model.hub.repos["owner/tiny"].about = {"pipeline_tag": "text-generation", "tags": ["code", "uncensored"]}
    model.run("owner/tiny", "--yes")
    assert (saved()["category"], saved()["uncensored"]) == ("coding", True)


def test_a_terminal_asks_only_when_unsure(model, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr("builtins.input", lambda q="": asked.append(q) or ("audio" if "category" in q.lower() else ""))
    assert model.run("owner/tiny") == 0
    assert saved()["category"] == "audio" and len([q for q in asked if "category" in q.lower()]) == 1
    model.hub.add("owner/known", {"a.gguf": b"x" * 1000})
    model.hub.repos["owner/known"].about = {"pipeline_tag": "text-generation"}
    asked.clear()
    assert model.run("owner/known") == 0
    assert not [q for q in asked if "category" in q.lower()] and saved("owner/known")["category"] == "chat"


def test_a_choice_made_earlier_is_kept_for_the_next_version(model):
    model.run("owner/tiny", "--yes", "--category", "vision")
    model.hub.repos["owner/tiny"].commit = "d" * 40
    model.run("owner/tiny", "--yes")
    assert saved()["category"] == "vision"


def test_changing_it_later(archived, capsys):
    assert archived.run("category", 1, "chat") == 0
    assert (saved()["category"], saved()["uncensored"]) == ("chat", False)
    assert archived.run("category", 1, "--uncensored") == 0
    assert (saved()["category"], saved()["uncensored"]) == ("chat", True)
    assert archived.run("category", 1, "chat", "--no-uncensored") == 0
    capsys.readouterr()
    assert archived.run("category", 1) == 0
    out = capsys.readouterr().out
    assert "Chat" in out and "Uncensored" not in out
    assert archived.run("category", 9, "chat") == 1
    with pytest.raises(SystemExit):
        archived.run("category", 1, "nonsense")


def test_the_newest_choice_wins(archived):
    def work(db):
        with db:
            db.execute("DELETE FROM categories")
            assert mv_categories.take(db, "owner/tiny", "chat", False, T1)
            assert mv_categories.take(db, "owner/tiny", "audio", True, T2)
            assert not mv_categories.take(db, "owner/tiny", "vision", False, T1)
        return mv_categories.get(db, "owner/tiny")
    found = db_rows(work)
    assert (found["category"], found["uncensored"], found["at"]) == ("audio", True, T2)


def test_saving_the_same_choice_again_is_not_a_newer_choice(archived):
    def work(db):
        with db:
            mv_categories.take(db, "owner/tiny", "chat", False, T1)
            mv_categories.put(db, "owner/tiny", "chat", False)
        return mv_categories.get(db, "owner/tiny")["at"]
    db_rows(lambda db: db.execute("DELETE FROM categories") and db.commit())
    assert db_rows(work) == T1


def test_an_older_list_gets_the_new_tables_and_still_opens_in_1_5(archived):
    """Version 1.5.0 refuses a newer catalogue version, so this must not raise it."""
    def drop(db):
        for table in ("categories", "cards", "model_topics"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
    db_rows(drop)
    [m] = db_rows(mv.summaries)
    assert m["category"] is None
    raw = sqlite3.connect(mv.DB_FILE)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 2
    raw.close()


def test_the_page_sees_the_choice_and_the_guess(archived):
    db_rows(lambda db: db.execute("DELETE FROM categories") and db.commit())
    [m] = mv_web.get_vault({})["models"]
    assert (m["category"], m["uncensored"], m["suggested"]) == (None, False, {"category": None, "uncensored": False})
    db_rows(lambda db: db.execute("UPDATE metadata_snapshots SET facts=?", (json.dumps({"task": "text-to-image"}),)) and db.commit())
    assert mv_web.get_vault({})["models"][0]["suggested"]["category"] == "image"
    assert mv_web.get_model({"id": "1"})["suggested"]["category"] == "image"
    archived.run("category", 1, "vision")
    [m] = mv_web.get_vault({})["models"]
    assert (m["category"], m["suggested"]) == ("vision", None)
    assert "categories" in mv_web.get_vault({})["features"]


def test_the_store_page_gets_a_guess(model):
    model.hub.repos["owner/tiny"].about = {"pipeline_tag": "text-generation", "tags": ["uncensored"]}
    assert mv_web.get_inspect({"link": "owner/tiny"})["category"] == {"category": "chat", "uncensored": True, "chosen": False}
    model.run("owner/tiny", "--yes", "--category", "audio")
    assert mv_web.get_inspect({"link": "owner/tiny"})["category"] == {"category": "audio", "uncensored": True, "chosen": True}


def test_the_page_can_choose_while_storing(model):
    body = {"action": "archive", "repo": "owner/tiny", "commit": "c" * 40, "picks": []}
    argv = lambda **more: db_rows(lambda db: mv_web.job_command(db, {**body, **more})["argv"])      # noqa: E731
    assert not [a for a in argv() if "category" in a or "uncensored" in a]
    assert argv(category="chat", uncensored=True)[-2:] == ["--category=chat", "--uncensored"]
    assert argv(category="chat", uncensored=False)[-2:] == ["--category=chat", "--no-uncensored"]
    for bad in ("nope", 5, ["chat"], "--yes", "uncensored"):
        with pytest.raises(mv_web.Refused):
            argv(category=bad)


def test_the_page_knows_the_same_categories():
    script = (Path(__file__).parent.parent / "web" / "app.js").read_text("utf-8")
    listed = script.split("const CATEGORIES = [", 1)[1].split("];", 1)[0]
    assert dict(re.findall(r'\["(\w+)", "([^"]+)"\]', listed)) == mv_categories.NAMES

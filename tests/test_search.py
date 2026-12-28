from datetime import datetime, timezone

import httpx2
import pytest

import modelvault as mv
import mv_search as ms
from conftest import blob

DOCUMENTED = b"""---
license: mit
tags: [abliterated]
---
# Model
This is an uncensored version of [org/base](https://x) created with abliteration (see the tool to know more).
"""


@pytest.fixture
def shop(vault, monkeypatch):
    hub = vault.hub
    hub.add("a/Base-abliterated-GGUF", {"README.md": DOCUMENTED, "m-Q4_K_M.gguf": blob(5000),
                                        "m-Q8_0.gguf": blob(9000)}, licence="mit",
            tags=["abliterated", "license:mit", "base_model:quantized:org/base"], downloads=50)
    hub.add("b/Other-abliterated", {"README.md": b"# Other\nGreat model.", "model.safetensors": blob(7000)},
            tags=["license:apache-2.0"], downloads=90)
    hub.add("c/Wild-Uncensored", {"README.md": b"# Wild\nFully uncensored.", "model.safetensors": blob(10)},
            tags=["abliterated-datasets", "uncensored"], downloads=70)
    hub.add("d/Plain", {"README.md": b"# Plain", "model.safetensors": blob(10)}, downloads=999)
    monkeypatch.setattr(ms, "can_ask", lambda: False)
    return vault


def label(repo="x/model", tags=(), card=""):
    return ms.label_model(repo, list(tags), card)


@pytest.mark.parametrize("card", [
    "This is an uncensored version of X created with abliteration.",
    "We removed the refusal direction from the residual stream.",
    "Weights were orthogonalized against it.",
    "Made using Heretic v1.2 with 200 trials.",
    "<p style='x'>The refusal <b>direction</b> was removed</p>",
    "An ARA abliteration by Someone, further refined.",
    "Uses remove-refusals-with-transformers.",
])
def test_a_card_that_describes_the_method_is_documented(card):
    name, evidence = label(card=card)
    assert name == "documented"
    assert evidence and "<" not in evidence[0]


@pytest.mark.parametrize("repo, tags, source", [
    ("x/Llama-Abliterated-GGUF", [], "name"), ("x/llama", ["abliterated"], "tag"),
    ("x/llama", ["abliteration"], "tag"),
])
def test_a_name_or_tag_alone_is_claimed(repo, tags, source):
    name, evidence = label(repo, tags, "# Some model\nVery good.")
    assert name == "claimed"
    assert any(source in e for e in evidence)


def test_uncensored_alone_is_unclear():
    name, evidence = label("x/Llama-Uncensored", ["uncensored"], "An uncensored finetune.")
    assert name == "unclear"
    assert "uncensored" in evidence[0].lower()


@pytest.mark.parametrize("card", ["This model is not abliterated.", "A non-abliterated finetune."])
def test_a_card_that_denies_it_is_unclear(card):
    name, evidence = label("x/llama-vs-abliterated", ["abliterated"], card)
    assert name == "unclear" and "ablit" in evidence[0]


def test_metadata_is_not_mistaken_for_a_description():
    assert label(card="---\ntags: [made with abliteration]\n---\n# Hi")[0] == "unclear"


def test_every_label_shows_short_clean_evidence():
    for repo, card in [("x/y", ""), ("x/abliterated", "\x1b[2J" + "word " * 500 + "refusal direction " + "x " * 500)]:
        _, evidence = label(repo, [], card)
        assert evidence and all(e.isprintable() and len(e) < 220 for e in evidence)


def test_search_downloads_no_weights(shop):
    assert shop.run("search") == 0
    assert shop.hub.requests
    assert all(r.url.path.endswith("/README.md") for r in shop.hub.requests)


def test_search_shows_what_the_owner_needs(shop, capsys):
    shop.run("search")
    out = capsys.readouterr().out
    for text in ("a/Base-abliterated-GGUF", "documented", "5.2 KB", "mit", "org/base", "GGUF",
                 "2026-12-01", "created with abliteration", "b/Other-abliterated", "claimed", "safetensors"):
        assert text in out
    assert "d/Plain" not in out
    assert out.index("b/Other") < out.index("a/Base")     # most downloaded first


def test_search_can_be_narrowed(shop, capsys):
    shop.run("search", "base", "--label", "documented")
    out = capsys.readouterr().out
    assert "a/Base" in out and "b/Other" not in out


def test_an_unreadable_card_is_said_so_not_guessed(shop, capsys):
    del shop.hub.repos["b/Other-abliterated"].files["README.md"]
    assert shop.run("search") == 0
    assert "no model card" in capsys.readouterr().out


def test_search_offline_is_explained(shop, capsys):
    shop.hub.offline = True
    assert shop.run("search") == 1
    assert "Hugging Face didn't answer" in capsys.readouterr().err


def test_archive_and_mark_from_the_results(shop, monkeypatch, capsys):
    monkeypatch.setattr(ms, "can_ask", lambda: True)
    answers = iter(["9", "m2", "2", "", "y", ""])      # bad number, mark, archive, suggested version, yes, category
    monkeypatch.setattr("builtins.input", lambda _p: next(answers))
    assert shop.run("search") == 0
    capsys.readouterr()
    shop.run("list")
    out = capsys.readouterr().out
    assert "a/Base-abliterated-GGUF" in out and "important" in out
    names = {m.name for m in shop.tg.messages.values()}
    assert "m-Q4_K_M.gguf" in names and "m-Q8_0.gguf" not in names


def test_marks_are_added_listed_and_removed(shop, capsys):
    assert shop.run("mark", "https://huggingface.co/a/Base-abliterated-GGUF") == 0
    shop.run("marks")
    assert "a/Base-abliterated-GGUF" in capsys.readouterr().out
    shop.run("unmark", "a/Base-abliterated-GGUF")
    capsys.readouterr()
    shop.run("marks")
    assert "a/Base" not in capsys.readouterr().out


def test_results_say_what_is_already_archived(shop, capsys):
    shop.run("a/Base-abliterated-GGUF", "--yes")
    capsys.readouterr()
    shop.run("search")
    assert "in your vault" in capsys.readouterr().out

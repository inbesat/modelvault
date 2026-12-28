"""What a model is, saved from its Hugging Face page so it outlives the original."""
from types import SimpleNamespace

import mv_connect
import mv_details
import mv_web
import modelvault as mv

GGUF = {"total": 134_515_008, "architecture": "llama", "context_length": 8192, "chat_template": "{% x %}"}
TINY = {"architecture": "llama", "parameters": 134_515_008, "context": 8192, "task": "text-generation",
        "base": "owner/base"}


def describe(hub, **more):
    hub.repos["owner/tiny"].about = {"gguf": GGUF, "pipeline_tag": "text-generation",
                                     "tags": ["gguf", "base_model:quantized:owner/base", "base_model:owner/base"], **more}


def ask(number=1):
    return mv_web.get_details({"id": str(number)})


def test_gguf_and_safetensors_models_are_both_understood():
    assert mv_details.facts_of(SimpleNamespace(gguf=GGUF, config={}, pipeline_tag="text-generation",
                                               tags=["base_model:owner/base"])) == TINY
    found = mv_details.facts_of(SimpleNamespace(safetensors=SimpleNamespace(total=2_000_000_000),
                                                config={"model_type": "qwen3_5"}, tags=None))
    assert found == {"architecture": "qwen3_5", "parameters": 2_000_000_000}


def test_nonsense_from_a_repo_is_left_out():
    strange = SimpleNamespace(gguf={"total": "many", "architecture": "a" * 500, "context_length": -1}, config=["x"],
                              pipeline_tag={"a": 1}, tags=["base_model:../../x", 7])
    assert mv_details.facts_of(strange) == {}
    assert mv_details.facts_of(SimpleNamespace()) == {}


def test_storing_a_model_keeps_its_details_after_the_original_is_gone(model):
    describe(model.hub)
    assert model.run("owner/tiny", "--yes") == 0
    del model.hub.repos["owner/tiny"]
    answer = ask()
    assert answer["facts"] == TINY and answer["at"]


def test_a_model_stored_earlier_gets_its_details_once(archived, monkeypatch):
    db = mv.open_db()
    db.execute("DELETE FROM metadata_snapshots")
    db.commit()
    db.close()
    describe(archived.hub)
    assert ask()["facts"] == TINY
    monkeypatch.setattr(mv, "HfApi", lambda: 1 / 0)
    assert ask()["facts"] == TINY


def test_nothing_is_saved_when_hugging_face_cant_be_asked(archived):
    db = mv.open_db()
    db.execute("DELETE FROM metadata_snapshots")
    db.commit()
    db.close()
    archived.hub.offline = True
    assert ask()["facts"] == {} and ask()["at"] is None
    archived.hub.offline = False
    describe(archived.hub)
    assert ask()["facts"] == TINY


def test_the_website_can_ask_for_details_too():
    assert "details" in mv_web.FEATURES and "/api/details" in mv_connect.SiteHandler.gets


# ---------------------------------------------------------------- more than one answer, and none at all

def about(number=1):
    db = mv.open_db()
    try:
        return mv_details.known(db, mv.find_model(db, str(number)))
    finally:
        db.close()


def test_the_model_card_is_saved_with_the_model(archived):
    found = about()
    assert found["card"] == "# tiny\n" and found["card_from"] == "huggingface" and found["answers"] == 1


def test_a_different_answer_is_kept_beside_the_first(archived):
    before = about()
    describe(archived.hub)
    assert archived.run("enrich", 1) == 0
    after = about()
    assert after["facts"] == TINY and before["facts"] == {}
    assert after["answers"] == 2
    archived.run("enrich", 1)
    assert about()["answers"] == 2


def test_details_come_from_the_archive_when_the_original_is_gone(model, capsys):
    model.files["README.md"] = b"---\nlicense: mit\nbase_model: owner/base\npipeline_tag: text-generation\n---\n# Hello\n"
    model.files["config.json"] = b'{"model_type": "qwen3", "max_position_embeddings": 4096}'
    model.run("owner/tiny", "--yes")
    db = mv.open_db()
    with db:
        db.execute("DELETE FROM metadata_snapshots")
    db.close()
    del model.hub.repos["owner/tiny"]
    before = dict(model.tg.messages)
    assert model.run("enrich") == 0
    assert "from the archive itself" in capsys.readouterr().out
    found = about()
    assert found["facts"] == {"architecture": "qwen3", "context": 4096, "task": "text-generation", "base": "owner/base"}
    assert found["family"] == "Qwen" and found["card"].endswith("# Hello\n") and found["source"] == "archive"
    assert model.tg.messages == before


def test_nothing_is_guessed(archived):
    assert about()["family"] is None and about()["facts"] == {}
    assert mv_details.facts_in_files("no metadata here", "[1, 2") == {}
    assert mv_details.facts_in_files("---\nbase_model: ../../x\n---\n", '{"model_type": 7}') == {}


def test_formats_and_quantizations_come_from_the_file_names():
    names = mv_details.read_names(["a/Tiny-8B.Q4_K_M.gguf", "Tiny-IQ2_XXS-00001-of-00002.gguf", "tiny-bf16.gguf",
                                   "mmproj-tiny-f16.gguf", "model.safetensors", "README.md", "Q4-notes.txt"], {})
    assert names == {"family": None, "formats": ["GGUF", "Safetensors"], "quantizations": ["BF16", "IQ2_XXS", "Q4_K_M"]}


def test_tensor_type_counts_are_sanitized():
    info = SimpleNamespace(safetensors=SimpleNamespace(total=999, parameters={
        "BF16": 970, "F32": 29, "U8": 0, "I32": -2, "bad": 8, "F16": "many"}))
    assert mv_details.facts_of(info) == {"parameters": 999, "precision": ["BF16", "F32"]}


def test_dashboard_uses_only_cached_facts(archived, monkeypatch):
    db = mv.open_db()
    try:
        model = mv.find_model(db, "1")
        mv_details.save(db, model["repo"], model["commit_id"],
                        {"architecture": "qwen3", "parameters": 12000000}, card="private card")
    finally:
        db.close()
    monkeypatch.setattr(mv, "HfApi", lambda: 1 / 0)
    [row] = mv_web.get_vault({})["models"]
    assert row["family"] == "Qwen" and row["parameters"] == 12000000
    assert row["formats"] == ["GGUF"] and row["quantizations"] == ["Q4_K_M"]
    assert "private card" not in str(row)
    [desktop] = mv_web.get_local_vault({})["models"]
    assert desktop["family"] == row["family"]
    local = mv_web.get_local_model({"id": "1"})
    assert local["facts"]["parameters"] == row["parameters"]
    assert local["formats"] == row["formats"] and "private card" not in str(local)

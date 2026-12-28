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
    db.execute("DROP TABLE details")
    db.commit()
    db.close()
    describe(archived.hub)
    assert ask()["facts"] == TINY
    monkeypatch.setattr(mv, "HfApi", lambda: 1 / 0)
    assert ask()["facts"] == TINY


def test_nothing_is_saved_when_hugging_face_cant_be_asked(archived):
    db = mv.open_db()
    db.execute("DROP TABLE details")
    db.commit()
    db.close()
    archived.hub.offline = True
    assert ask() == {"facts": {}, "at": None}
    archived.hub.offline = False
    describe(archived.hub)
    assert ask()["facts"] == TINY


def test_the_website_can_ask_for_details_too():
    assert "details" in mv_web.FEATURES and "/api/details" in mv_connect.SiteHandler.gets

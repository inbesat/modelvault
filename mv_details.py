"""What a stored model is: its architecture, size in parameters, context length, base model and model card.

Hugging Face works most of this out from the files. It is saved when a model is stored, because the page it
comes from can disappear. When it already has, the archive's own README.md and config.json are read instead.
Whatever nobody stated stays unknown.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import PurePosixPath

import modelvault as mv
import mv_catalogue as mc

READ_LIMIT = 2_000_000       # README.md and config.json are far smaller than this
CARD_LIMIT = 200_000

# Only names that are certain from the architecture. Many models use Llama's, so this says how a model is
# built and not who made it.
FAMILIES = (("llama", "Llama"), ("mllama", "Llama"), ("mistral", "Mistral"), ("ministral", "Mistral"),
            ("mixtral", "Mixtral"), ("qwen", "Qwen"), ("gemma", "Gemma"), ("phi", "Phi"), ("deepseek", "DeepSeek"),
            ("gpt2", "GPT-2"), ("gpt_oss", "GPT-OSS"), ("gpt-oss", "GPT-OSS"), ("gpt_neox", "GPT-NeoX"),
            ("gptneox", "GPT-NeoX"), ("falcon", "Falcon"), ("granite", "Granite"), ("olmo", "OLMo"), ("bert", "BERT"),
            ("roberta", "BERT"), ("whisper", "Whisper"), ("cohere", "Command"), ("command", "Command"), ("glm", "GLM"),
            ("chatglm", "GLM"), ("mamba", "Mamba"), ("rwkv", "RWKV"), ("starcoder", "StarCoder"), ("t5", "T5"),
            ("stablelm", "StableLM"), ("internlm", "InternLM"), ("minicpm", "MiniCPM"), ("smollm", "SmolLM"),
            ("nemotron", "Nemotron"), ("exaone", "EXAONE"), ("bloom", "BLOOM"), ("clip", "CLIP"), ("vit", "ViT"))
FORMATS = {".gguf": "GGUF", ".safetensors": "Safetensors", ".onnx": "ONNX", ".bin": "PyTorch", ".pt": "PyTorch",
           ".pth": "PyTorch", ".ckpt": "PyTorch", ".h5": "TensorFlow", ".msgpack": "Flax", ".tflite": "TFLite"}
QUANT = re.compile(r"(?:^|[-_.])((?:I?Q\d+(?:_[0-9A-Z]{1,3}){0,3})|TQ\d_\d|BF16|F16|F32)(?=[-_.]|$)", re.IGNORECASE)
REPO_NAME = r"[\w\-][\w.\-]{0,95}/[\w\-][\w.\-]{0,95}"


def word(value) -> str | None:
    """A short plain name, or nothing. The repo's owner chose this text."""
    return value if isinstance(value, str) and re.fullmatch(r"[\w.\-]{1,80}", value) else None


def number(value) -> int | None:
    return value if type(value) is int and 0 < value < 10 ** 15 else None


def group(value) -> dict:
    return value if isinstance(value, dict) else {}


def facts_of(info) -> dict:
    """The known facts in Hugging Face's answer about a model. Anything odd or missing is left out."""
    gguf, config = group(getattr(info, "gguf", None)), group(getattr(info, "config", None))
    base = next((t[11:] for t in getattr(info, "tags", None) or []
                 if isinstance(t, str) and re.fullmatch(rf"base_model:{REPO_NAME}", t)), None)
    changed = getattr(info, "last_modified", None)
    types = group(getattr(getattr(info, "safetensors", None), "parameters", None))
    precision = sorted(k for k, n in types.items() if isinstance(k, str)
                       and re.fullmatch(r"(?:BF16|F(?:16|32|64)|F8_E[45]M[23]|[IU](?:8|16|32|64))", k) and number(n))
    found = {"precision": precision, "architecture": word(gguf.get("architecture")) or word(config.get("model_type")),
             "parameters": number(gguf.get("total")) or number(getattr(getattr(info, "safetensors", None), "total", None)),
             "context": number(gguf.get("context_length")) or number(config.get("max_position_embeddings")),
             "task": word(getattr(info, "pipeline_tag", None)), "base": base,
             "quantized_with": word(group(config.get("quantization_config")).get("quant_method")),
             "author": word(getattr(info, "author", None)),
             "last_changed": changed.isoformat(timespec="seconds") if isinstance(changed, datetime) else None}
    return {name: value for name, value in found.items() if value}


def facts_in_files(card: str | None, config: str | None) -> dict:
    """The same facts, as far as a model's own README.md and config.json state them."""
    try:
        settings = group(json.loads(config or "{}"))
    except (ValueError, RecursionError):
        settings = {}
    text = group(settings.get("text_config")) or settings
    head = re.match(r"\A---\s*\n(.*?)\n---\s*(\n|\Z)", card or "", re.DOTALL)
    stated = dict(re.findall(r"^(base_model|pipeline_tag):[ \t]*['\"]?([\w./\-]+)['\"]?[ \t]*$", head[1], re.MULTILINE)) if head else {}
    base = stated.get("base_model", "")
    found = {"architecture": word(settings.get("model_type")), "context": number(text.get("max_position_embeddings")),
             "task": word(stated.get("pipeline_tag")), "base": base if re.fullmatch(REPO_NAME, base) else None,
             "quantized_with": word(group(settings.get("quantization_config")).get("quant_method"))}
    return {name: value for name, value in found.items() if value}


def read_names(paths, facts: dict) -> dict:
    """What file names and the architecture show: {"family", "formats", "quantizations"}."""
    architecture = facts.get("architecture", "").lower()
    formats, quants = set(), set()
    for path in paths:
        file = PurePosixPath(path)
        if kind := FORMATS.get(file.suffix.lower()):
            formats.add(kind)
        if file.suffix.lower() == ".gguf" and not mv.HELPER.search(path) and (hit := QUANT.findall(mv.SHARD.sub("", path)[:-5])):
            quants.add(hit[-1].upper())
    return {"family": next((name for start, name in FAMILIES if architecture.startswith(start)), None),
            "formats": sorted(formats), "quantizations": sorted(quants)}


# ---------------------------------------------------------------- saving and reading back

def save(db, repo: str, commit: str, facts: dict, card: str | None = None, source: str = "huggingface") -> None:
    """Keep this answer. The same answer isn't kept twice, and a different one never replaces an earlier one."""
    digest = mc.metadata_sha256(facts, card)
    with db:
        last = db.execute("SELECT * FROM metadata_snapshots WHERE repo=? AND commit_id=? AND source=? ORDER BY id DESC",
                          (repo, commit, source)).fetchone()
        if last and last["card"] is None and card is not None and json.loads(last["facts"]) == facts:
            db.execute("UPDATE OR IGNORE metadata_snapshots SET card=?, content_sha256=? WHERE id=?", (card, digest, last["id"]))
        else:
            db.execute("INSERT OR IGNORE INTO metadata_snapshots(repo, commit_id, source, facts, card, content_sha256, "
                       "captured_at) VALUES(?,?,?,?,?,?,?)",
                       (repo, commit, source, json.dumps(facts), card, digest, mv.now()))


def saved(db, m) -> list:
    """Every saved answer for a model's version, newest first."""
    return db.execute("SELECT * FROM metadata_snapshots WHERE repo=? AND commit_id=? ORDER BY id DESC",
                      (m["repo"], m["commit_id"])).fetchall()


def describe_list(db, models) -> None:
    """Add local file formats and cached facts in batches without reading cards or contacting the Hub."""
    paths, facts = {}, {}
    for row in db.execute("SELECT model_id, path FROM files"):
        paths.setdefault(row["model_id"], []).append(row["path"])
    for row in db.execute("SELECT repo, commit_id, facts FROM metadata_snapshots WHERE id IN "
                          "(SELECT MAX(id) FROM metadata_snapshots GROUP BY repo, commit_id, source) "
                          "ORDER BY source='huggingface'"):
        facts.setdefault((row["repo"], row["commit_id"]), {}).update(json.loads(row["facts"]))
    for m in models:
        info = facts.get((m["repo"], m["commit"]), {})
        m.update(read_names(paths.get(m["id"], []), info))
        for key in ("parameters", "architecture", "task", "context"):
            if key in info:
                m[key] = info[key]


def known(db, m) -> dict:
    """What is saved about a model, without asking anyone. Hugging Face's answer wins over the archive's own files."""
    rows = saved(db, m)
    facts, card = {}, None
    for source in ("archive", "huggingface"):
        if row := next((r for r in rows if r["source"] == source), None):
            facts |= json.loads(row["facts"])
        if row := next((r for r in rows if r["source"] == source and r["card"] is not None), None):
            card = row
    paths = [f["path"] for f in mv.model_files(db, m["id"])]
    return {"facts": facts, "at": rows[0]["captured_at"] if rows else None, "source": rows[0]["source"] if rows else None,
            "answers": len(rows), "card": card["card"] if card else None, "card_from": card["source"] if card else None,
            "card_at": card["captured_at"] if card else None, **read_names(paths, facts)}


def of_model(db, m) -> dict:
    """`known` without the card's text, asking Hugging Face for the facts only if nothing was saved."""
    if not saved(db, m):
        try:
            save(db, m["repo"], m["commit_id"], facts_of(mv.HfApi().model_info(m["repo"], revision=m["commit_id"])))
        except (mv.HfHubHTTPError, mv.httpx.HTTPError, OSError, ValueError):
            pass
    found = known(db, m)
    return {**found, "card": found["card"] is not None}


# ---------------------------------------------------------------- filling in what is missing

async def from_hub(db, m) -> bool:
    """Save the facts and the model card of exactly the archived version. False if Hugging Face didn't give them."""
    try:
        info = await asyncio.to_thread(lambda: mv.HfApi().model_info(m["repo"], revision=m["commit_id"]))
    except (mv.HfHubHTTPError, mv.httpx.HTTPError, OSError, ValueError):
        return False
    from mv_search import read_card
    async with mv.web_client() as http:
        card = await read_card(http, m["repo"], m["commit_id"])
    save(db, m["repo"], m["commit_id"], facts_of(info), card)
    return True


async def stored_text(db, client, m, path: str) -> str | None:
    """A small text file read back from Telegram and checked, or None if the archive doesn't have it."""
    f = next((f for f in mv.model_files(db, m["id"]) if f["path"].lower() == path), None)
    if f is None or f["size"] > READ_LIMIT or not mv.file_complete(db, f):
        return None
    parts, whole, data = mv.file_parts(db, f["id"]), mv.FileHash(f["size"]), b""
    messages = await mv.get_part_messages(client, m["channel"], parts)
    for p in parts:
        async for piece in mv.read_part(client, messages[p["message_id"]], p, mv.SilentProgress()):
            whole.update(piece)
            data += piece
    if not whole.matches(f):
        raise mv.DamagedError(f"{path} doesn't match the original.")
    return data.decode("utf-8", "replace")


async def from_archive(db, client, m) -> bool:
    """Save what the archive's own files say. False if it has neither of them."""
    card, config = await stored_text(db, client, m, "readme.md"), await stored_text(db, client, m, "config.json")
    if card is None and config is None:
        return False
    save(db, m["repo"], m["commit_id"], facts_in_files(card, config), card and card[:CARD_LIMIT], "archive")
    return True


async def cmd_enrich(args) -> None:
    """Fill in missing details of models that are already stored. Uploads nothing."""
    db, client = mv.open_db(), None
    try:
        if args.model:
            models = [mv.find_model(db, args.model)]
        else:
            models = [m for m in db.execute("SELECT * FROM models WHERE status != 'incomplete' ORDER BY id")
                      if known(db, m)["card"] is None]
        if not models:
            print("Every model already has its details.")
        for m in models:
            found = await from_hub(db, m)
            where = "from Hugging Face"
            if not found or known(db, m)["card"] is None:
                try:
                    client = client or await mv.connect(mv.load_config())
                    if await from_archive(db, client, m):
                        where = "from Hugging Face and the archive" if found else "from the archive itself"
                        found = True
                except mv.VaultError as e:
                    if not found:
                        print(f"{m['id']:>4}  {m['repo']}: nothing saved. {e}")
                        continue
            print(f"{m['id']:>4}  {m['repo']}: " + (f"saved {where}" if found else "no details found, so they stay unknown"))
    finally:
        if client:
            await client.disconnect()
        db.close()

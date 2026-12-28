"""What a stored model is: its architecture, size in parameters, context length and base model.

Hugging Face works these out from the files. They are saved when a model is stored, because the
page they come from can disappear. Models stored earlier are asked about once, when first opened.
"""
from __future__ import annotations

import json
import re

import modelvault as mv

TABLE = """CREATE TABLE IF NOT EXISTS details(
  repo TEXT NOT NULL, commit_id TEXT NOT NULL, facts TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(repo, commit_id))"""


def word(value) -> str | None:
    """A short plain name, or nothing. The repo's owner chose this text."""
    return value if isinstance(value, str) and re.fullmatch(r"[\w.\-]{1,80}", value) else None


def number(value) -> int | None:
    return value if type(value) is int and 0 < value < 10 ** 15 else None


def facts_of(info) -> dict:
    """The known facts in Hugging Face's answer about a model. Anything odd or missing is left out."""
    gguf, config = (value if isinstance(value, dict) else {} for value in (getattr(info, "gguf", None), getattr(info, "config", None)))
    base = next((t[11:] for t in getattr(info, "tags", None) or []
                 if isinstance(t, str) and re.fullmatch(r"base_model:[\w\-][\w.\-]{0,95}/[\w\-][\w.\-]{0,95}", t)), None)
    found = {"architecture": word(gguf.get("architecture")) or word(config.get("model_type")),
             "parameters": number(gguf.get("total")) or number(getattr(getattr(info, "safetensors", None), "total", None)),
             "context": number(gguf.get("context_length")), "task": word(getattr(info, "pipeline_tag", None)), "base": base}
    return {name: value for name, value in found.items() if value}


def save(db, repo: str, commit: str, facts: dict) -> None:
    db.execute(TABLE)
    with db:
        db.execute("INSERT OR REPLACE INTO details VALUES(?,?,?,?)", (repo, commit, json.dumps(facts), mv.now()))


def of_model(db, m) -> dict:
    """{"facts", "at"} for a model, asking Hugging Face only if nothing was saved."""
    for attempt in range(2):
        db.execute(TABLE)
        row = db.execute("SELECT * FROM details WHERE repo=? AND commit_id=?", (m["repo"], m["commit_id"])).fetchone()
        if row or attempt:
            break
        try:
            facts = facts_of(mv.HfApi().model_info(m["repo"], revision=m["commit_id"]))
        except (mv.HfHubHTTPError, mv.httpx.HTTPError, OSError, ValueError):
            break
        save(db, m["repo"], m["commit_id"], facts)
    return {"facts": json.loads(row["facts"]), "at": row["at"]} if row else {"facts": {}, "at": None}

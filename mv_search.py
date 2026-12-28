"""Finding abliterated models. Reads listings and model cards only, never weights."""
from __future__ import annotations

import asyncio
import html
import re
import sys

import httpx2
from huggingface_hub.errors import HfHubHTTPError

import modelvault as mv

SORTS = {"downloads": "downloads", "updated": "last_modified", "likes": "likes"}
CARD_LIMIT = 200_000
AT_ONCE = 5

METHOD = re.compile(r"""
    refusal[ ]+(direction|vector|feature|subspace)s?
  | (directional|refusal)[ ]ablation
  | orthogonali[sz]
  | (created|made|produced|processed|modified|built|generated|edited|uncensored|removed)
        \b[^.\n]{0,60}\b(with|using|via|by|through)\b[^.\n]{0,40}\b(abliterat|heretic\b)
  | \babliteration[ ](by|with|using|via|method|technique|process|was)\b
  | remove-refusals-with-transformers
""", re.IGNORECASE | re.VERBOSE)
DENIAL = re.compile(r"\b(not|isn'?t|never|non|without|no)\b[ -]{1,3}(been |an? |any )?ablit", re.IGNORECASE)
CLAIM = re.compile(r"ablit", re.IGNORECASE)
UNCENSORED = re.compile(r"uncensored", re.IGNORECASE)


def can_ask() -> bool:
    return sys.stdin.isatty()


def card_text(card: str) -> str:
    """The prose of a model card, without its metadata, HTML or link addresses."""
    text = re.sub(r"\A---\s*\n.*?\n---\s*(\n|\Z)", "", card, flags=re.DOTALL)
    text = re.sub(r"<(style|script)\b.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^<>]*>", "", text))
    return re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)


def quote(text: str, match: re.Match, width: int = 160) -> str:
    """The words around a match, cut to one short printable line."""
    start = max(text.rfind("\n", 0, match.start()) + 1, match.start() - width // 2)
    line = text[start:start + width].split("\n")[0]
    return mv.shown(re.sub(r"\s+", " ", line).strip(" #*>|"))


def label_model(repo: str, tags: list[str], card: str | None) -> tuple[str, list[str]]:
    """(label, evidence). The evidence says exactly what the label rests on."""
    text = card_text(card or "")
    if hit := DENIAL.search(text):
        return "unclear", [f'card says: "{quote(text, hit)}"']
    if hit := METHOD.search(text):
        return "documented", [f'card says: "{quote(text, hit)}"']
    evidence = []
    if CLAIM.search(repo):
        evidence.append("the name says abliterated")
    if named := [t for t in tags if t.lower() in ("abliterated", "abliteration")]:
        evidence.append(f"tagged {mv.shown(named[0])}")
    if evidence:
        missing = "there is no model card to read" if card is None else "the card doesn't describe how"
        return "claimed", [*evidence, missing]
    if UNCENSORED.search(repo) or UNCENSORED.search(text) or "uncensored" in tags:
        return "unclear", ['only says "uncensored", which isn\'t the same as abliterated']
    return "unclear", ["no model card to read" if card is None else "nothing about abliteration was found"]


async def read_card(http, repo: str, revision: str | None = None) -> str | None:
    """The start of a model card, or None if there isn't a readable one."""
    try:
        async with http.stream("GET", mv.hf_hub_url(repo, "README.md", revision=revision),
                               headers={"Range": f"bytes=0-{CARD_LIMIT - 1}"}) as r:
            if r.status_code not in (200, 206):
                return None
            data = b""
            async for piece in r.aiter_bytes():
                data += piece
                if len(data) >= CARD_LIMIT:
                    break
            return data[:CARD_LIMIT].decode("utf-8", "replace")
    except httpx2.HTTPError:
        return None


def list_candidates(words: str, sort: str, limit: int) -> list:
    """Models with "abliterated" in the name or tags, without duplicates."""
    expand = ["lastModified", "tags", "downloads", "likes", "gated", "baseModels", "siblings"]
    options = {"sort": SORTS[sort], "limit": limit, "expand": expand}
    api = mv.HfApi()
    try:
        found = [*api.list_models(search=f"abliterated {words}".strip(), **options),
                 *api.list_models(search=words or None, filter="abliterated", **options)]
    except (HfHubHTTPError, httpx2.HTTPError) as e:
        raise mv.VaultError(f"Hugging Face didn't answer properly: {type(e).__name__}")
    unique = {m.id: m for m in found}.values()
    return sorted(unique, key=lambda m: getattr(m, SORTS[sort]) or 0, reverse=True)[:limit]


def base_models(m) -> list[str]:
    if isinstance(m.base_models, dict):
        return [b["id"] for b in m.base_models.get("models", []) if b.get("id")]
    return sorted({t.rsplit(":", 1)[1] for t in m.tags or [] if t.startswith("base_model:")})


def formats(m) -> list[str]:
    ends = {".gguf": "GGUF", ".safetensors": "safetensors", ".bin": "PyTorch", ".onnx": "ONNX"}
    names = [s.rfilename.lower() for s in m.siblings or []]
    found = [label for end, label in ends.items() if any(n.endswith(end) for n in names)]
    return (["MLX"] if "mlx" in (m.tags or []) else []) + found or ["other"]


async def describe(http, gate, m) -> dict:
    async with gate:
        card = await read_card(http, m.id)
        try:
            info = await asyncio.to_thread(mv.inspect_repo, m.id, None)
            small, choices, default = mv.build_choices(info["files"])
            total = sum(f["size"] for f in info["files"])
            suggested = sum(f["size"] for f in small) + sum(choices[i]["size"] for i in default)
        except mv.VaultError:
            total = suggested = None
    label, evidence = label_model(m.id, m.tags or [], card)
    licence = next((t[8:] for t in m.tags or [] if t.startswith("license:")), None)
    return {"repo": m.id, "label": label, "evidence": evidence, "size": total, "suggested": suggested,
            "license": licence, "base": base_models(m), "formats": formats(m), "gated": bool(m.gated),
            "downloads": m.downloads or 0, "likes": m.likes or 0,
            "updated": m.last_modified.date().isoformat() if m.last_modified else None}


async def search(words: str = "", sort: str = "downloads", limit: int = 10) -> list[dict]:
    candidates = await asyncio.to_thread(list_candidates, words, sort, limit)
    gate = asyncio.Semaphore(AT_ONCE)
    async with mv.web_client() as http:
        return list(await asyncio.gather(*(describe(http, gate, m) for m in candidates)))


async def evidence(repo: str) -> dict:
    """The label for one model and what it rests on."""
    def ask():
        try:
            return mv.HfApi().model_info(repo, expand=["tags"]).tags or []
        except (HfHubHTTPError, httpx2.HTTPError) as e:
            raise mv.VaultError(f"Hugging Face didn't answer properly: {type(e).__name__}")
    tags = await asyncio.to_thread(ask)
    async with mv.web_client() as http:
        label, found = label_model(repo, tags, await read_card(http, repo))
    return {"label": label, "evidence": found}


def set_mark(db, repo: str, important: bool) -> None:
    with db:
        if important:
            db.execute("INSERT OR IGNORE INTO marks VALUES(?,?)", (repo, mv.now()))
        else:
            db.execute("DELETE FROM marks WHERE repo=?", (repo,))


def marked(db) -> dict[str, str]:
    return {r["repo"]: r["at"] for r in db.execute("SELECT * FROM marks ORDER BY at, repo")}


def cmd_mark(args) -> None:
    repo = mv.parse_link(args.link)[0]
    set_mark(mv.open_db(), repo, args.command == "mark")
    print(f"{repo} is {'marked as important' if args.command == 'mark' else 'no longer marked'}.")


def cmd_marks(_args) -> None:
    db = mv.open_db()
    saved = {r["repo"] for r in db.execute("SELECT repo FROM models WHERE status != 'incomplete'")}
    if not marked(db):
        print("Nothing is marked as important.")
    for repo in marked(db):
        print(f"  {repo}  ({'in your vault' if repo in saved else 'not archived yet'})")


def print_result(number: int, r: dict, saved: set, marks: dict) -> None:
    notes = [n for n, yes in (("in your vault", r["repo"] in saved), ("important", r["repo"] in marks),
                              ("gated", r["gated"])) if yes]
    size = "size unknown" if r["size"] is None else \
        f"{mv.human(r['suggested'])} suggested, {mv.human(r['size'])} for everything"
    print(f"\n{number:>3}. {r['repo']}" + (f"  [{', '.join(notes)}]" if notes else ""))
    print(f"     {r['label']}: {'; '.join(r['evidence'])}")
    print(f"     {size}  |  {', '.join(r['formats'])}  |  licence {mv.shown(r['license'] or 'not stated')}"
          f"  |  updated {r['updated'] or 'unknown'}")
    if r["base"]:
        print(f"     based on {mv.shown(', '.join(r['base'][:3]))}")


def cmd_search(args) -> int | None:
    results = asyncio.run(search(" ".join(args.words), args.sort, args.limit))
    results = [r for r in results if args.label in (None, r["label"])]
    db = mv.open_db()
    saved = {r["repo"] for r in db.execute("SELECT repo FROM models WHERE status != 'incomplete'")}
    if not results:
        print("No abliterated models matched.")
        return None
    for i, r in enumerate(results, 1):
        print_result(i, r, saved, marked(db))
    print("\nLabels describe what the repo says about itself. ModelVault hasn't tested the models.")
    while can_ask():
        answer = input("\nNumber to archive, m and a number to mark as important, or Enter to finish: "
                       ).strip().lower()
        if not answer:
            break
        pick = re.fullmatch(r"(m?)\s*(\d+)", answer)
        if not pick or not 1 <= int(pick[2]) <= len(results):
            print("Please type a number from the list, like 2 or m2.")
            continue
        repo = results[int(pick[2]) - 1]["repo"]
        if pick[1]:
            set_mark(db, repo, True)
            print(f"{repo} is marked as important.")
        else:
            return mv.main(["archive", repo])
    return None

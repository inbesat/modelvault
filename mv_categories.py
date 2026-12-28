"""Which category a model belongs to: Chat, Coding, Vision and so on.

ModelVault suggests one from what Hugging Face says and the owner can change it at any time. "Uncensored" is a
label on top of the category. The choice belongs to the model, so every archived version of it shares one.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import modelvault as mv

NAMES = {"chat": "Chat", "coding": "Coding", "vision": "Vision", "image": "Image and video", "audio": "Audio",
         "embeddings": "Embeddings", "other": "Other"}
UNCENSORED = "uncensored"

# These tables are extra, so the catalogue keeps its version and ModelVault 1.5.0 can still open it.
TABLES = {
    "categories": "repo TEXT PRIMARY KEY, category TEXT NOT NULL, uncensored INTEGER NOT NULL, at TEXT NOT NULL",
    # The message about a model in the storage group, and whether it still has to be brought up to date.
    "cards": "repo TEXT PRIMARY KEY, message_id INTEGER, stale INTEGER NOT NULL DEFAULT 0",
    # Which topic of the storage group an archive's files are in.
    "model_topics": "model_id INTEGER PRIMARY KEY REFERENCES models(id), topic INTEGER NOT NULL",
}

TASKS = {task: category for category, tasks in {
    "image": "text-to-image image-to-image text-to-video image-to-video video-to-video image-text-to-image "
             "image-text-to-video unconditional-image-generation text-to-3d image-to-3d",
    "audio": "text-to-speech text-to-audio audio-to-audio automatic-speech-recognition audio-classification "
             "voice-activity-detection audio-text-to-text",
    "embeddings": "sentence-similarity feature-extraction text-ranking",
    "vision": "video-text-to-text visual-question-answering document-question-answering image-classification "
              "zero-shot-image-classification video-classification object-detection zero-shot-object-detection "
              "image-segmentation mask-generation depth-estimation keypoint-detection image-to-text "
              "image-feature-extraction",
    "chat": "text-generation any-to-any translation text-classification fill-mask summarization question-answering "
            "image-text-to-text",
}.items() for task in tasks.split()}
CENSOR_FREE = re.compile(r"uncensor|ablit|heretic", re.IGNORECASE)
CODE_NAME = re.compile(r"(?:^|[-_.])(?:coder?|codestral|starcoder\d*|devstral|codellama|codegemma|codeqwen)(?:[-_.\d]|$)",
                       re.IGNORECASE)
SEEING_NAME = re.compile(r"(?:^|[-_.\d])(?:vl|vlm|vision|ocr|llava|pixtral|moondream|internvl|minicpm-?v|smolvlm)",
                         re.IGNORECASE)


def suggest(repo: str, task=None, tags=()) -> tuple[str | None, bool]:
    """(category or None when unsure, whether it looks uncensored). The model's owner wrote all of this."""
    tags = [t.lower() for t in tags or () if isinstance(t, str)]
    name = repo.rpartition("/")[2]
    free = bool(CENSOR_FREE.search(name)) or any(CENSOR_FREE.match(t) for t in tags)
    category = TASKS.get(task) if isinstance(task, str) else None
    if category in (None, "chat") and (CODE_NAME.search(name) or "code" in tags):
        category = "coding"
    elif task == "image-text-to-text" and SEEING_NAME.search(name):
        category = "vision"      # most chat models can see by now, so only the ones made for it
    return category, free


def shelf(category: str | None, uncensored) -> str:
    """The topic of the storage group that new files go to."""
    return UNCENSORED if uncensored else category or "other"


def said(category: str, uncensored) -> str:
    return NAMES[category] + (", Uncensored" if uncensored else "")


# ---------------------------------------------------------------- saving

def prepare(db) -> None:
    """Add the tables to a catalogue that doesn't have them yet."""
    there = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for name, columns in TABLES.items():
        if name not in there:
            db.execute(f"CREATE TABLE IF NOT EXISTS {name}({columns})")


def get(db, repo: str) -> dict | None:
    row = db.execute("SELECT * FROM categories WHERE repo=?", (repo,)).fetchone()
    return {"category": row["category"], "uncensored": bool(row["uncensored"]), "at": row["at"]} if row else None


def take(db, repo: str, category: str, uncensored, at: str) -> bool:
    """Keep this choice unless a newer one is saved already. Returns whether it changed anything."""
    mine = get(db, repo)
    if mine and (mine["at"] > at or (mine["category"], mine["uncensored"]) == (category, bool(uncensored))):
        return False
    db.execute("INSERT OR REPLACE INTO categories(repo, category, uncensored, at) VALUES(?,?,?,?)",
               (repo, category, int(bool(uncensored)), at))
    return True


def put(db, repo: str, category: str, uncensored) -> bool:
    """Save the owner's choice, and note that the other PCs haven't seen it yet."""
    mine, at = get(db, repo), mv.now()
    if mine and at <= mine["at"]:        # another PC's clock may be ahead, and this choice is still the newest
        at = (datetime.fromisoformat(mine["at"]) + timedelta(seconds=1)).isoformat(timespec="seconds")
    changed = take(db, repo, category, uncensored, at)
    if changed:
        tell_later(db, repo)
    return changed


def tell_later(db, repo: str) -> None:
    db.execute("INSERT INTO cards(repo, stale) VALUES(?,1) ON CONFLICT(repo) DO UPDATE SET stale=1", (repo,))


def fill(db, models: list[dict]) -> None:
    """Add the category to each model, or a suggestion if none was chosen yet."""
    chosen = {r["repo"]: r for r in db.execute("SELECT * FROM categories")}
    tasks = dict(db.execute("SELECT repo, json_extract(facts, '$.task') FROM metadata_snapshots ORDER BY id").fetchall())
    for m in models:
        row = chosen.get(m["repo"])
        guess, free = suggest(m["repo"], tasks.get(m["repo"]))
        m["category"], m["uncensored"] = (row["category"], bool(row["uncensored"])) if row else (None, False)
        m["suggested"] = None if row else {"category": guess, "uncensored": free}


# ---------------------------------------------------------------- choosing

def for_page(db, repo: str, task, tags) -> dict:
    """What the store page should start with."""
    if mine := get(db, repo):
        return {"category": mine["category"], "uncensored": mine["uncensored"], "chosen": True}
    category, free = suggest(repo, task, tags)
    return {"category": category, "uncensored": free, "chosen": False}


def ask(repo: str) -> str:
    print(f"\nWhat kind of model is {repo}?\n  " + ", ".join(NAMES))
    while True:
        answer = input("  Category [other]: ").strip().lower() or "other"
        if answer in NAMES:
            return answer
        print("  Type one of those words.")


def choose(db, info: dict, args) -> None:
    """Settle the category of a model that is about to be stored."""
    mine = get(db, info["repo"])
    guess, free = suggest(info["repo"], info.get("details", {}).get("task"), info.get("tags"))
    wanted, label = getattr(args, "category", None), getattr(args, "uncensored", None)
    if mine and wanted is None and label is None:
        return
    category = wanted or (mine["category"] if mine else guess)
    if category is None:
        category = "other" if args.yes else ask(info["repo"])
    if label is None:
        label = mine["uncensored"] if mine else free
    with db:
        put(db, info["repo"], category, label)
    print(f"Category: {said(category, label)}")


def somebody_listens(db) -> bool:
    """Whether a changed category has to be sent anywhere: to the storage group or the public list."""
    import mv_group
    import mv_publish
    return mv_group.saved(db) is not None or mv_publish.settings_file().exists()


async def send(db) -> None:
    """Send changed categories to the other PCs, and then to the public list."""
    import mv_group
    import mv_publish
    if await mv_group.share(db):         # otherwise this PC may not know the newest choice yet
        await mv_publish.show_categories(db)


async def cmd_category(args) -> None:
    """Show or change the category of a stored model."""
    db = mv.open_db()
    try:
        if args.share:
            await send(db)
            return
        if not args.model:
            raise mv.VaultError("Which model? Use its number from `list`.")
        m = mv.find_model(db, args.model)
        mine = get(db, m["repo"])
        if args.category is None and args.uncensored is None:
            if mine:
                print(f"{m['repo']}: {said(mine['category'], mine['uncensored'])}")
            else:
                row = {"repo": m["repo"]}
                fill(db, [row])
                guess = row["suggested"]
                print(f"{m['repo']}: not chosen yet." + (f" It looks like {said(guess['category'], guess['uncensored'])}."
                                                         if guess["category"] else ""))
            return
        if not mine and args.category is None:
            raise mv.VaultError(f"Choose a category too: {', '.join(NAMES)}.")
        label = args.uncensored if args.uncensored is not None else bool(mine and mine["uncensored"])
        category = args.category or mine["category"]
        with db:
            put(db, m["repo"], category, label)
        print(f"{m['repo']}: {said(category, label)}")
        if somebody_listens(db):
            await send(db)
    finally:
        db.close()

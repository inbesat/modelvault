"""The storage group: one private Telegram group with a topic for each category.

Telegram channels can't have topics, so new models go to a group next to the channel. What is already in the
channel stays there and keeps working. The group is private and only its topic Discussion is open for talking.

Another PC with the same Telegram login finds the group by a message ModelVault keeps in it. The topic General
holds one short message for each stored model, which is also how a changed category reaches the other PCs. Only
messages this account sent are believed, because other members can write in the group too.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from telethon import errors, functions, types, utils

import modelvault as mv
import mv_catalogue as mc
import mv_categories

TITLE = "ModelVault storage"
ABOUT = "Private model storage. Keep this group private, and don't delete its topics: that deletes the models in them."
TOPICS = {**mv_categories.NAMES, mv_categories.UNCENSORED: "Uncensored", "discussion": "Discussion"}
OPEN = "discussion"                    # the one topic where members can write
COLORS = (0x6FB9F0, 0xFFD67E, 0xCB86DB, 0x8EEE98, 0xFF93B2, 0xFB6F5F)      # the only ones Telegram allows
GENERAL = 1                            # every group with topics has this one
MARKER = "ModelVault storage group. Keep this message, because other PCs find the group by it."
LINK_DAYS, LINK_USES = 7, 5
SHOWN = 10                             # versions of one model to list in General
KEY = "storage_group"
AGAIN = "python modelvault.py group"
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00"


class Group(NamedTuple):
    chat: int
    topics: dict[str, int]
    marker: int | None


class Gone(mv.VaultError):
    """The saved group can't be opened any more."""


# ---------------------------------------------------------------- remembering it

def saved(db, cfg: dict | None = None) -> Group | None:
    """The storage group this PC knows, if it belongs to the channel in use."""
    try:
        channel = (cfg or mv.load_config())["channel"]
        found = json.loads(mc.recall(db, KEY) or "null")
    except (mv.VaultError, ValueError):
        return None
    return Group(found["chat"], found["topics"], found["marker"]) if found and found["beside"] == channel else None


def save(db, cfg: dict, group: Group) -> None:
    with db:
        mc.remember(db, KEY, json.dumps({"beside": cfg["channel"], **group._asdict()}))


def marker_text(beside: int, topics: dict[str, int]) -> str:
    return f"{MARKER}\nGROUP {beside} " + " ".join(f"{name}={topic}" for name, topic in topics.items())


def read_marker(text: str, beside: int) -> dict[str, int] | None:
    found = re.fullmatch(re.escape(MARKER) + r"\nGROUP (-\d+)((?: [a-z]+=\d+)*)\s*", text or "")
    if not found or int(found[1]) != beside:
        return None
    return {name: int(topic) for name, topic in (pair.split("=") for pair in found[2].split()) if name in TOPICS}


# ---------------------------------------------------------------- finding it

def own_private_group(chat) -> bool:
    return bool(isinstance(chat, types.Channel) and chat.megagroup and chat.creator and not chat.username and not chat.usernames)


async def look(client, db, cfg: dict) -> Group | None:
    """Find a group another PC made with this account, by the message it left. Only reads."""
    found = []
    try:
        async for dialog in client.iter_dialogs():
            if not own_private_group(dialog.entity):
                continue
            async for message in client.iter_messages(dialog.entity, search="ModelVault"):
                topics = read_marker(message.raw_text, cfg["channel"]) if message.out else None
                if topics is not None:
                    found.append(Group(utils.get_peer_id(dialog.entity), topics, message.id))
                    break
    except errors.RPCError:      # a bot can't list its chats, and a busy Telegram is no reason to stop
        return None
    if not found:
        return None
    group = max(found)           # if two PCs made one at the same moment, both choose the same
    save(db, cfg, group)
    return group


async def known(client, db, cfg: dict) -> Group | None:
    return saved(db, cfg) or await look(client, db, cfg)


async def meet(client, cfg: dict) -> None:
    """After a new login, Telegram's library only knows chats it has seen in the list of chats."""
    db = mv.open_db()
    try:
        group = saved(db, cfg)
    finally:
        db.close()
    if group is None:
        return
    try:
        await client.get_input_entity(group.chat)
    except ValueError:
        async for _ in client.iter_dialogs():
            pass


async def open_group(client, group: Group):
    """The group as Telegram describes it now."""
    try:
        chat = await client.get_entity(group.chat)
    except (errors.ChannelInvalidError, errors.ChannelPrivateError, ValueError):
        chat = None
    if not isinstance(chat, types.Channel) or getattr(chat, "left", False):
        raise Gone(f"The storage group can't be opened any more. Make a new one with: {AGAIN}")
    return chat


async def destination(client, db, cfg: dict) -> int:
    """The chat for a new model: the storage group if there is one, or else the channel."""
    group = await known(client, db, cfg)
    if group is None:
        return cfg["channel"]
    if not own_private_group(await open_group(client, group)):
        raise mv.VaultError("The storage group is public or belongs to another account now, so nothing was stored. "
                            "Make it private in Telegram, then try again.")
    return group.chat


async def problem(client, cfg: dict) -> str | None:
    """What is wrong with the storage group. Empty when it is fine, None when there isn't one."""
    db = mv.open_db()
    try:
        group = saved(db, cfg)
    finally:
        db.close()
    if group is None:
        return None
    try:
        if not own_private_group(await open_group(client, group)):
            return "it is public or belongs to another account now, so nothing new is stored in it"
        lost = await deleted_topics(client, group, TOPICS)
    except Gone as e:
        return str(e)
    return f"topics are missing: {', '.join(TOPICS[n] for n in lost)}. To make them again: {AGAIN}" if lost else ""


def chats(db, cfg: dict) -> list[int]:
    group = saved(db, cfg)
    return [cfg["channel"], *([group.chat] if group else [])]


# ---------------------------------------------------------------- topics

async def settle(client, request) -> None:
    """Change a setting that may be right already."""
    try:
        await client(request)
    except errors.BadRequestError as e:
        if "NOT_MODIFIED" not in str(e) and "NotModified" not in type(e).__name__:
            raise


async def deleted_topics(client, group: Group, names) -> list[str]:
    """Which of these topics the group doesn't have, or no longer has."""
    names = list(names)
    there = [group.topics[n] for n in names if n in group.topics]
    if there:
        reply = await client(functions.messages.GetForumTopicsByIDRequest(peer=group.chat, topics=there))
        there = {t.id for t in reply.topics if not isinstance(t, types.ForumTopicDeleted)}
    return [n for n in names if group.topics.get(n) not in there]


async def add_topics(client, db, cfg: dict, group: Group, names) -> Group:
    for name in names:
        color = COLORS[list(TOPICS).index(name) % len(COLORS)]
        reply = await client(functions.messages.CreateForumTopicRequest(peer=group.chat, title=TOPICS[name], icon_color=color))
        topic = next((u.id if isinstance(u, types.UpdateMessageID) else u.message.id for u in reply.updates
                      if isinstance(u, (types.UpdateMessageID, types.UpdateNewChannelMessage))), None)
        if topic is None:
            raise mv.VaultError(f"Telegram didn't confirm the topic {TOPICS[name]}. Run this again: {AGAIN}")
        group = group._replace(topics={**group.topics, name: topic})
        save(db, cfg, group)
        await close_topic(client, group, name)
    return await keep_marker(client, db, cfg, group) if names else group


async def close_topic(client, group: Group, name: str) -> None:
    if name != OPEN:
        await settle(client, functions.messages.EditForumTopicRequest(peer=group.chat, topic_id=group.topics[name], closed=True))


async def keep_marker(client, db, cfg: dict, group: Group) -> Group:
    """Write down in the group which topic is which. The other PCs read it."""
    text = marker_text(cfg["channel"], group.topics)
    if group.marker is not None:
        try:
            await client.edit_message(group.chat, group.marker, text, link_preview=False, parse_mode=None)
            return group
        except errors.MessageNotModifiedError:
            return group
        except errors.MessageIdInvalidError:
            pass                 # someone deleted it
    message = await client.send_message(group.chat, text, link_preview=False, parse_mode=None, silent=True)
    group = group._replace(marker=message.id)
    save(db, cfg, group)
    return group


def topic_of(db, m) -> int | None:
    row = db.execute("SELECT topic FROM model_topics WHERE model_id=?", (m["id"],)).fetchone()
    return row["topic"] if row else None


def note_topic(db, model_id: int, topic: int) -> None:
    db.execute("INSERT OR REPLACE INTO model_topics(model_id, topic) VALUES(?,?)", (model_id, topic))


async def place(client, db, cfg: dict, m) -> int | None:
    """The topic for a model's files, checked before anything is uploaded. None outside the group."""
    group = saved(db, cfg)
    if group is None or m["channel"] != group.chat:
        return None
    mine = mv_categories.get(db, m["repo"])
    name = mv_categories.shelf(mine["category"], mine["uncensored"]) if mine else mv_categories.shelf(None, False)
    before = topic_of(db, m)
    try:
        if before is not None and not await deleted_topics(client, group._replace(topics={name: before}), [name]):
            return before        # a model stays where it began, even if its category changes later
        if await deleted_topics(client, group, [name]):
            print(f"The topic {TOPICS[name]} isn't in the group any more, so it is made again.")
            group = await add_topics(client, db, cfg, group, [name])
    except (errors.ChannelInvalidError, errors.ChannelPrivateError):
        raise Gone(f"The storage group can't be opened any more. Make a new one with: {AGAIN}")
    with db:
        note_topic(db, m["id"], group.topics[name])
    return group.topics[name]


def topic_in(message) -> int | None:
    """The topic a message is in, or None for General."""
    reply = getattr(message, "reply_to", None)
    if not getattr(reply, "forum_topic", False):
        return None
    return reply.reply_to_top_id or reply.reply_to_msg_id


# ---------------------------------------------------------------- making it

def by_hand(problem) -> mv.VaultError:
    return mv.VaultError(f"Telegram didn't let ModelVault make the group ({problem}). You can make it yourself: in Telegram, with the "
                         f"account ModelVault uses, make a new private group called \"{TITLE}\" and turn on Topics in its settings. "
                         f"Then run this again, and it does the rest: {AGAIN}")


async def make_or_adopt(client, db, cfg: dict) -> Group:
    """A new group, or an own group with the right name: made by hand, or left over from a try that was cut off."""
    async for dialog in client.iter_dialogs():
        chat = dialog.entity
        if own_private_group(chat) and chat.title == TITLE and not [
                m async for m in client.iter_messages(chat, search="ModelVault") if m.out and (m.raw_text or "").startswith(MARKER)]:
            break
    else:
        try:
            reply = await client(functions.channels.CreateChannelRequest(title=TITLE, about=ABOUT, megagroup=True, forum=True))
        except errors.FloodWaitError:
            raise
        except errors.BadRequestError as e:
            raise by_hand(e)
        chat = reply.chats[0]
    group = Group(utils.get_peer_id(chat), {}, None)
    save(db, cfg, group)
    return group


async def build(client, db, cfg: dict) -> str:
    """Make the group, or finish and repair the one that is there. Returns a new invite link."""
    group = await known(client, db, cfg)
    if group:
        try:
            await open_group(client, group)
        except Gone:
            print("The earlier group can't be opened any more, so a new one is made.")
            group = None
    group = group or await make_or_adopt(client, db, cfg)
    chat = await open_group(client, group)
    if not own_private_group(chat):
        raise mv.VaultError("The storage group is public or belongs to another account now. Make it private in Telegram, then try again.")
    if not chat.forum:
        await settle(client, functions.channels.ToggleForumRequest(channel=group.chat, enabled=True, tabs=False, sidebar=False))
    group = await keep_marker(client, db, cfg, group)
    print("Making the topics...")
    group = await add_topics(client, db, cfg, group, await deleted_topics(client, group, TOPICS))
    for name in TOPICS:          # a try that was cut off can leave one open
        await close_topic(client, group, name)
    await settle(client, functions.messages.EditForumTopicRequest(peer=group.chat, topic_id=GENERAL, closed=True))
    await settle(client, functions.messages.EditChatDefaultBannedRightsRequest(
        peer=group.chat, banned_rights=types.ChatBannedRights(until_date=None, change_info=True, invite_users=True,
                                                              pin_messages=True, manage_topics=True)))
    await settle(client, functions.channels.TogglePreHistoryHiddenRequest(channel=group.chat, enabled=False))
    await update_cards(client, db, group)
    until = datetime.now(timezone.utc) + timedelta(days=LINK_DAYS)
    invite = await client(functions.messages.ExportChatInviteRequest(peer=group.chat, expire_date=until, usage_limit=LINK_USES))
    return invite.link


async def cmd_group(args) -> None:
    """Make the storage group. Running it again finishes or repairs it and gives a new invite link."""
    cfg, db, client = mv.load_config(), mv.open_db(), None
    try:
        if not args.yes and input(f"Make a private Telegram group called \"{TITLE}\", with a topic for each category?\n"
                                  "New models will be stored there. Your channel stays as it is. [y/N] "
                                  ).strip().lower() not in ("y", "yes"):
            print("Nothing was made.")
            return
        client = await mv.connect(cfg)
        if (await client.get_me()).bot:
            raise mv.VaultError("A bot can't make a group. Run setup again with your own Telegram account.")
        try:
            link = await build(client, db, cfg)
        except errors.FloodWaitError as e:
            raise mv.VaultError(f"Telegram asked for a {e.seconds // 60 + 1} minute break. "
                                "Run the same command after that and it will continue.")
        print("The storage group is ready. New models are stored there from now on. Anyone who opens the invite link can "
              "see every model, so only send it to people you trust.")
        print(f"Invite link for {LINK_USES} people, for {LINK_DAYS} days: {link}")
    finally:
        db.close()
        if client:
            await client.disconnect()


# ---------------------------------------------------------------- the list in General

def card_text(db, repo: str) -> str:
    """The message about one model: for people, with a last line for ModelVault."""
    stored = db.execute("SELECT m.*, (SELECT SUM(size) FROM files WHERE model_id=m.id) AS size FROM models m "
                        "WHERE repo=? AND status != 'incomplete' ORDER BY id", (repo,)).fetchall()
    mine = mv_categories.get(db, repo)
    kind = mv_categories.said(mine["category"], mine["uncensored"]) if mine else "Not sorted yet"
    lines = [repo, kind, f"https://huggingface.co/{repo}"]
    for m in stored[-SHOWN:]:
        about = f"Version {m['commit_id'][:8]}, {mv.human(m['size'] or 0)}"
        if m["manifest_message"]:
            about += f": https://t.me/c/{utils.resolve_id(m['channel'])[0]}/{m['manifest_message']}"
        lines.append(about)
    choice = f"{mine['category']} {'uncensored ' if mine['uncensored'] else ''}{mine['at']}" if mine else f"- {mv.now()}"
    return "\n".join([*lines, f"CATEGORY {choice}"])


def read_card(text: str) -> dict | None:
    """What a card says about a model's category. None if it isn't a card, "category" None if nobody chose one."""
    from mv_sync import REPO
    lines = (text or "").strip().split("\n")
    found = re.fullmatch(rf"CATEGORY (-|[a-z]+) (uncensored )?({STAMP})", lines[-1])
    if len(lines) < 2 or not found or not REPO.fullmatch(lines[0]) or found[1] not in ("-", *mv_categories.NAMES):
        return None
    return {"repo": lines[0], "category": None if found[1] == "-" else found[1], "uncensored": bool(found[2]), "at": found[3],
            "versions": len([line for line in lines if line.startswith("Version ")])}


async def read_cards(client, db, group: Group) -> int:
    """Take over newer choices from the other PCs. Returns how many categories changed here."""
    cards: dict[str, list] = {}
    async for message in client.iter_messages(group.chat, search="CATEGORY"):
        if message.out and topic_in(message) is None and (card := read_card(message.raw_text)):
            cards.setdefault(card["repo"], []).append((message.id, card))
    here = {r["repo"] for r in db.execute("SELECT repo FROM models")}
    changed = 0
    with db:
        for repo in here & cards.keys():
            first = min(cards[repo], key=lambda c: c[0])
            chosen = [c for _, c in cards[repo] if c["category"]]
            if chosen:
                newest = max(chosen, key=lambda c: c["at"])
                changed += mv_categories.take(db, repo, newest["category"], newest["uncensored"], newest["at"])
            mine = mv_categories.get(db, repo)
            told = first[1]
            versions = db.execute("SELECT COUNT(*) FROM models WHERE repo=? AND status != 'incomplete'", (repo,)).fetchone()[0]
            stale = min(versions, SHOWN) > told["versions"] or (
                bool(mine) and (mine["category"], mine["uncensored"]) != (told["category"], told["uncensored"]))
            db.execute("INSERT INTO cards(repo, message_id, stale) VALUES(?,?,?) ON CONFLICT(repo) DO UPDATE SET "
                       "message_id=excluded.message_id, stale=MAX(stale, excluded.stale)", (repo, first[0], stale))
    return changed


async def update_cards(client, db, group: Group) -> None:
    """Post or change the cards that are out of date. A problem here never undoes or fails anything else."""
    cards = {r["repo"]: r for r in db.execute("SELECT * FROM cards")}
    repos = [r["repo"] for r in db.execute("SELECT repo FROM models WHERE status != 'incomplete' GROUP BY repo ORDER BY MIN(id)")]
    try:
        for repo in repos:
            card = cards.get(repo)
            number = card["message_id"] if card else None
            if number is not None and not card["stale"]:
                continue
            chosen, text = mv_categories.get(db, repo), card_text(db, repo)
            if number is not None:
                try:
                    await client.edit_message(group.chat, number, text, link_preview=False, parse_mode=None)
                except errors.MessageNotModifiedError:
                    pass
                except errors.MessageIdInvalidError:
                    number = None      # it was deleted, so post it again
            if number is None:
                number = (await client.send_message(group.chat, text, link_preview=False, parse_mode=None, silent=True)).id
            with db:
                changed = mv_categories.get(db, repo) != chosen      # by the page, while this was being sent
                db.execute("INSERT OR REPLACE INTO cards(repo, message_id, stale) VALUES(?,?,?)", (repo, number, changed))
    except (errors.RPCError, OSError, ValueError):
        print("The list in the storage group couldn't be updated now. The next sync does it.")


async def after_storing(client, db, cfg: dict, m) -> None:
    """Bring the card of a model that was just stored up to date."""
    group = saved(db, cfg)
    if group:
        with db:
            mv_categories.tell_later(db, m["repo"])
        await update_cards(client, db, group)


async def share(db) -> bool:
    """Send changed categories to the group, for the other PCs. Returns whether theirs could be read too."""
    cfg = mv.load_config()
    group = saved(db, cfg)
    if group is None:
        print("There is no storage group, so the category is saved on this PC only.")
        return True
    try:
        client = await mv.connect(cfg)
    except (OSError, errors.RPCError):
        print("Telegram can't be reached now. The next sync sends the change to the storage group.")
        return False
    try:
        await read_cards(client, db, group)
        for _ in range(5):       # the page can change more of them while this is running
            await update_cards(client, db, group)
            if not db.execute("SELECT 1 FROM cards WHERE stale AND repo IN (SELECT repo FROM models WHERE status != 'incomplete')"
                              ).fetchone():
                print("The list in the storage group is up to date.")
                break
        return True
    except (OSError, errors.RPCError):
        print("The list in the storage group couldn't be updated now. The next sync does it.")
        return False
    finally:
        await client.disconnect()

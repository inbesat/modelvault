"""The storage group: making it, finding it from another PC, and putting files in the right topic."""
import json

import pytest
from telethon import errors, functions, types, utils

import modelvault as mv
import mv_categories
import mv_group
import mv_web
from conftest import CHANNEL, blob
from fakes import FakeGroup


@pytest.fixture
def grouped(model):
    """A connected vault with a storage group. Nothing is stored yet."""
    assert model.run("group", "--yes") == 0
    model.chat, model.group = next(iter(model.tg.groups.items()))
    return model


@pytest.fixture
def two(grouped, monkeypatch):
    """Two computers with the same Telegram login. Starts on the first, which made the group."""
    first, second = mv.DB_FILE, grouped.home / "second.db"
    grouped.second = lambda: monkeypatch.setattr(mv, "DB_FILE", second)
    grouped.first = lambda: monkeypatch.setattr(mv, "DB_FILE", first)
    return grouped


def ask_db(work):
    db = mv.open_db()
    try:
        found = work(db)
        db.commit()
        return found
    finally:
        db.close()


def rows():
    return ask_db(mv.summaries)


def cards(group):
    return [m for m in group.messages.values() if "\nCATEGORY " in m.raw_text]


def titles_of_files(group):
    return {group.topics[m.reply_to.reply_to_msg_id].title for m in group.messages.values() if m.document}


# ---------------------------------------------------------------- making it

def test_making_the_group(model, capsys):
    assert model.run("group", "--yes") == 0
    [(chat, group)] = model.tg.groups.items()
    assert not group.entity.username
    assert [t.title for t in group.topics.values()] == ["General", *mv_categories.NAMES.values(), "Uncensored", "Discussion"]
    assert {t.title for t in group.topics.values() if not t.closed} == {"Discussion"}, "only the talking topic is open"
    assert group.rights.invite_users and group.rights.manage_topics and group.rights.pin_messages and group.rights.change_info
    assert not group.rights.send_messages and group.history_hidden is False
    said = capsys.readouterr().out.strip().splitlines()
    assert "https://t.me/+invite1" in said[-1]
    assert model.tg.messages == {}, "the channel stays as it is"
    found = ask_db(mv_group.saved)
    assert found.chat == chat and set(found.topics) == set(mv_group.TOPICS)


def test_it_asks_first(model, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _q="": "")
    assert model.run("group") == 0
    assert model.tg.groups == {} and "Nothing was made" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _q="": "y")
    assert model.run("group") == 0 and len(model.tg.groups) == 1


def test_running_it_again_repairs_it_and_gives_a_new_link(grouped, capsys):
    topics = dict(grouped.group.topics)
    capsys.readouterr()
    assert grouped.run("group", "--yes") == 0
    assert len(grouped.tg.groups) == 1 and list(grouped.group.topics) == list(topics)
    assert "invite2" in capsys.readouterr().out
    grouped.group.drop_topic(grouped.group.titled("Audio"))
    assert grouped.run("group", "--yes") == 0
    assert grouped.group.titled("Audio") == ask_db(mv_group.saved).topics["audio"]
    assert [m for m in grouped.group.messages.values() if f"audio={grouped.group.titled('Audio')}" in m.raw_text]


def test_a_group_that_was_cut_off_halfway_is_finished(model):
    model.tg.refuse[functions.messages.CreateForumTopicRequest] = ConnectionError("offline")
    assert model.run("group", "--yes") == 1
    assert len(model.tg.groups) == 1
    model.tg.refuse.clear()
    assert model.run("group", "--yes") == 0
    [group] = model.tg.groups.values()
    assert len(group.topics) == 1 + len(mv_group.TOPICS)


def test_a_group_made_by_hand_is_used(model):
    """What to do when Telegram refuses to make one."""
    model.tg.refuse[functions.channels.CreateChannelRequest] = errors.BadRequestError(None, "CHANNELS_TOO_MUCH")
    assert model.run("group", "--yes") == 1
    group = FakeGroup(900, mv_group.TITLE, forum=False)
    model.tg.groups[utils.get_peer_id(group.entity)] = group
    assert model.run("group", "--yes") == 0
    assert len(model.tg.groups) == 1 and group.entity.forum and len(group.topics) == 1 + len(mv_group.TOPICS)


def test_when_telegram_refuses_it_says_how_to_make_it_by_hand(model, capsys):
    model.tg.refuse[functions.channels.CreateChannelRequest] = errors.BadRequestError(None, "CHANNELS_TOO_MUCH")
    assert model.run("group", "--yes") == 1
    said = capsys.readouterr().err
    assert mv_group.TITLE in said and "Topics" in said


def test_a_bot_cannot(model, capsys):
    model.tg.is_bot = True
    assert model.run("group", "--yes") == 1
    assert "bot" in capsys.readouterr().err and model.tg.groups == {}
    assert model.run("owner/tiny", "--yes") == 0 and model.run("sync") == 0      # and everything else still works


@pytest.mark.parametrize("change", [{"username": "public"}, {"creator": False}, {"megagroup": False}])
def test_other_peoples_or_public_groups_are_never_used(grouped, change):
    for name, value in change.items():
        setattr(grouped.group.entity, name, value)
    ask_db(lambda db: db.execute("DELETE FROM local_identity WHERE key='storage_group'"))
    assert grouped.run("owner/tiny", "--yes") == 0
    assert grouped.tg.messages and not titles_of_files(grouped.group)


def test_a_group_that_became_public_gets_nothing_new(grouped, capsys):
    grouped.group.entity.username = "everyone"
    assert grouped.run("owner/tiny", "--yes") == 1
    assert "public" in capsys.readouterr().err
    assert not titles_of_files(grouped.group) and not grouped.tg.messages and rows() == []


def test_a_message_from_someone_else_does_not_make_a_group_ours(model):
    group = FakeGroup(901, "Party")
    group.add(mv_group.marker_text(CHANNEL, {"chat": 2}), out=False)
    model.tg.groups[utils.get_peer_id(group.entity)] = group
    model.run("owner/tiny", "--yes")
    assert not [m for m in group.messages.values() if m.document] and ask_db(mv_group.saved) is None


def test_a_group_of_another_channel_is_not_used(model):
    group = FakeGroup(902, mv_group.TITLE)
    group.add(mv_group.marker_text(-1009, {"chat": 2}))
    model.tg.groups[utils.get_peer_id(group.entity)] = group
    model.run("owner/tiny", "--yes")
    assert not [m for m in group.messages.values() if m.document]


def test_switching_to_another_channel_forgets_the_group(grouped):
    cfg = json.loads(mv.CONFIG.read_text("utf-8"))
    mv.CONFIG.write_text(json.dumps({**cfg, "channel": -1002}), "utf-8")
    assert ask_db(mv_group.saved) is None


# ---------------------------------------------------------------- storing

@pytest.mark.parametrize("options, topic", [
    (("--category", "coding"), "Coding"), (("--category", "image"), "Image and video"),
    (("--category", "coding", "--uncensored"), "Uncensored"), ((), "Other")])
def test_files_and_the_list_go_to_the_right_topic(grouped, options, topic, tmp_path):
    assert grouped.run("owner/tiny", "--yes", *options) == 0
    assert grouped.tg.messages == {} and titles_of_files(grouped.group) == {topic}
    [m] = rows()
    assert m["status"] == "stored"
    assert grouped.run("verify", 1) == 0 and grouped.run("scan") == 0
    assert grouped.run("restore", 1, tmp_path / "out") == 0
    for name, data in grouped.files.items():
        assert (tmp_path / "out" / "owner_tiny" / name).read_bytes() == data


def test_old_models_stay_in_the_channel_and_keep_working(archived, tmp_path):
    before = dict(archived.tg.messages)
    assert archived.run("group", "--yes") == 0
    [group] = archived.tg.groups.values()
    assert archived.run("owner/tiny", "--yes") == 0, "already there, so it isn't stored twice"
    assert archived.tg.messages == before and not titles_of_files(group)
    assert archived.run("verify", 1) == 0 and archived.run("restore", 1, tmp_path / "out") == 0
    [card] = cards(group)
    assert card.raw_text.startswith("owner/tiny\n") and card.reply_to is None


def test_a_cut_off_upload_continues_in_the_same_topic(grouped):
    grouped.tg.offline_from = 4
    assert grouped.run("owner/tiny", "--yes", "--category", "chat") == 1
    grouped.tg.offline_from = None
    assert grouped.run("category", 1, "audio") == 0
    assert grouped.run("archive", "owner/tiny", "--resume-id", 1, "--yes") == 0
    assert titles_of_files(grouped.group) == {"Chat"} and grouped.run("verify", 1) == 0


def test_an_upload_that_began_in_the_channel_ends_there(model):
    model.tg.offline_from = 4
    model.run("owner/tiny", "--yes")
    model.tg.offline_from = None
    model.run("group", "--yes")
    assert model.run("owner/tiny", "--yes") == 0
    [group] = model.tg.groups.values()
    assert not titles_of_files(group) and model.run("verify", 1) == 0


def test_a_repair_goes_to_the_same_topic(grouped):
    grouped.run("owner/tiny", "--yes", "--category", "vision")
    grouped.run("category", 1, "chat")
    part = next(m for m in grouped.group.messages.values() if m.name and m.name.endswith("part002"))
    grouped.tg.corrupt(part.id, grouped.chat)
    assert grouped.run("verify", 1) == 1
    assert grouped.run("repair", 1, "--yes") == 0
    assert titles_of_files(grouped.group) == {"Vision"} and grouped.run("verify", 1) == 0


def test_a_deleted_topic_is_made_again_before_anything_is_uploaded(grouped):
    old = grouped.group.titled("Coding")
    grouped.group.drop_topic(old)
    assert grouped.run("owner/tiny", "--yes", "--category", "coding") == 0
    new = grouped.group.titled("Coding")
    assert new != old and grouped.group.topics[new].closed and titles_of_files(grouped.group) == {"Coding"}
    assert ask_db(mv_group.saved).topics["coding"] == new


def test_models_whose_topic_was_deleted_can_be_repaired(grouped):
    grouped.run("owner/tiny", "--yes", "--category", "coding")
    grouped.group.drop_topic(grouped.group.titled("Coding"))
    assert grouped.run("scan") == 1
    assert grouped.run("repair", 1, "--yes") == 0
    assert titles_of_files(grouped.group) == {"Coding"} and grouped.run("verify", 1) == 0


def test_a_deleted_group_says_what_to_do_and_uploads_nothing(grouped, capsys):
    grouped.tg.groups.clear()
    grouped.tg.gone = (grouped.chat,)
    assert grouped.run("owner/tiny", "--yes") == 1
    assert "modelvault.py group" in capsys.readouterr().err
    assert rows() == [] and not grouped.tg.messages
    assert grouped.run("group", "--yes") == 0 and grouped.run("owner/tiny", "--yes") == 0


# ---------------------------------------------------------------- the other computer

def test_the_other_pc_finds_the_group_by_itself(two):
    two.second()
    assert two.run("owner/tiny", "--yes", "--category", "chat") == 0
    assert titles_of_files(two.group) == {"Chat"} and not two.tg.messages


def test_sync_brings_models_and_their_categories(two, tmp_path, capsys):
    two.run("owner/tiny", "--yes", "--category", "coding", "--uncensored")
    before = {i: m.raw_text for i, m in two.group.messages.items()}
    two.second()
    assert two.run("sync") == 0
    [m] = rows()
    assert (m["repo"], m["category"], m["uncensored"], m["status"]) == ("owner/tiny", "coding", True, "stored")
    assert {i: m.raw_text for i, m in two.group.messages.items()} == before, "nothing to change, so nothing is posted"
    assert two.run("verify", 1) == 0 and two.run("restore", 1, tmp_path / "out") == 0
    part = next(m for m in two.group.messages.values() if m.name and m.name.endswith("part002"))
    two.tg.corrupt(part.id, two.chat)
    assert two.run("repair", 1, "--yes") == 0
    assert titles_of_files(two.group) == {"Uncensored"}, "a repair from this PC goes to the same topic"


def test_changing_a_category_reaches_the_other_pc(two):
    two.run("owner/tiny", "--yes", "--category", "chat")
    two.second()
    two.run("sync")
    assert two.run("category", 1, "audio") == 0
    assert len(cards(two.group)) == 1, "the card is changed, not posted again"
    two.first()
    assert rows()[0]["category"] == "chat"
    two.run("sync")
    assert rows()[0]["category"] == "audio"


def test_a_change_made_offline_is_sent_later(grouped, capsys):
    grouped.run("owner/tiny", "--yes", "--category", "chat")
    grouped.tg.refuse["edit_message"] = ConnectionError("offline")
    assert grouped.run("category", 1, "audio") == 0
    assert rows()[0]["category"] == "audio" and "CATEGORY chat" in cards(grouped.group)[0].raw_text
    grouped.tg.refuse.clear()
    assert grouped.run("category", "--share") == 0
    assert "CATEGORY audio" in cards(grouped.group)[0].raw_text


def test_a_problem_with_the_list_never_fails_a_finished_upload(grouped):
    grouped.tg.refuse["send_message"] = errors.FloodWaitError(None, capture=600)
    assert grouped.run("owner/tiny", "--yes") == 0
    assert rows()[0]["status"] == "stored" and not cards(grouped.group)
    grouped.tg.refuse.clear()
    grouped.run("sync")
    assert len(cards(grouped.group)) == 1


def test_a_deleted_card_is_posted_again(grouped):
    grouped.run("owner/tiny", "--yes")
    del grouped.group.messages[cards(grouped.group)[0].id]
    grouped.run("category", 1, "chat")
    assert "CATEGORY chat" in cards(grouped.group)[0].raw_text


def test_what_other_people_write_in_the_group_changes_nothing(two, capsys):
    two.run("owner/tiny", "--yes", "--category", "chat")
    card = cards(two.group)[0].raw_text
    listing = next(m for m in two.group.messages.values() if m.raw_text.startswith("MANIFEST"))
    talk = two.group.titled("Discussion")
    two.group.add(card.replace("CATEGORY chat", "CATEGORY audio").replace("2026", "2999"), talk, out=False)
    two.group.add(listing.raw_text, talk, out=False, data=listing.data.replace(b"owner/tiny", b"owner/evil"),
                  document=listing.document)
    two.second()
    two.run("sync")
    assert [(m["repo"], m["category"]) for m in rows()] == [("owner/tiny", "chat")]


@pytest.mark.parametrize("text", [
    "owner/tiny\nx\nCATEGORY nonsense 2026-12-29T10:00:00+00:00", "owner/tiny\nx\nCATEGORY chat yesterday",
    "../evil\nx\nCATEGORY chat 2026-12-29T10:00:00+00:00", "CATEGORY chat 2026-12-29T10:00:00+00:00", "", "owner/tiny"])
def test_broken_cards_are_ignored(text):
    assert mv_group.read_card(text) is None


def test_sync_goes_on_when_the_group_cannot_be_opened(two, capsys):
    two.run("group", "--yes")
    two.tg.groups.clear()
    two.tg.gone = (two.chat,)
    assert two.run("sync") == 0
    assert "group" in capsys.readouterr().out


def test_models_stored_before_the_group_get_on_the_list_once_sorted(archived):
    ask_db(lambda db: db.execute("DELETE FROM categories"))
    archived.run("group", "--yes")
    [group] = archived.tg.groups.values()
    assert "CATEGORY - " in cards(group)[0].raw_text and "Not sorted yet" in cards(group)[0].raw_text
    archived.run("category", 1, "vision")
    assert len(cards(group)) == 1 and "CATEGORY vision" in cards(group)[0].raw_text
    archived.run("sync")
    assert rows()[0]["category"] == "vision"


def test_without_a_group_nothing_is_posted(archived):
    before = dict(archived.tg.messages)
    assert archived.run("category", 1, "chat") == 0 and archived.run("category", "--share") == 0
    assert archived.run("sync") == 0 and archived.tg.messages == before and not archived.tg.groups


# ---------------------------------------------------------------- the page

def test_status_says_whether_there_is_a_group(grouped):
    assert mv_web.get_status({})["group"] == {"ready": True}
    assert "invite" not in json.dumps(mv_web.get_status({})) and str(grouped.chat) not in json.dumps(mv_web.get_status({}))


def test_status_without_a_group(archived):
    assert mv_web.get_status({})["group"] == {"ready": False}


def test_changing_the_category_from_the_page(grouped):
    grouped.run("owner/tiny", "--yes")
    assert mv_web.post_category({"id": 1, "category": "coding", "uncensored": True}) is True
    assert (rows()[0]["category"], rows()[0]["uncensored"]) == ("coding", True)
    assert "CATEGORY other" in cards(grouped.group)[0].raw_text
    for bad in ({}, {"id": 1}, {"id": 1, "category": "x"}, {"id": "1", "category": "chat"},
                {"id": 1, "category": "chat", "uncensored": "yes"}):
        with pytest.raises(mv_web.Refused):
            mv_web.post_category(bad)


def test_doctor_checks_the_group(grouped, capsys, monkeypatch):
    import mv_health
    import mv_watch
    monkeypatch.setattr(mv_watch, "network_is_honest", lambda: True)
    monkeypatch.setattr(mv_health, "telegram_state", lambda: ("ready", ""))
    assert grouped.run("doctor") == 0
    assert "Storage group: private" in capsys.readouterr().out
    grouped.group.drop_topic(grouped.group.titled("Coding"))
    assert grouped.run("doctor") == 1 and "Coding" in capsys.readouterr().out
    grouped.group.entity.username = "everyone"
    assert grouped.run("doctor") == 1 and "public" in capsys.readouterr().out
    grouped.tg.groups.clear()
    grouped.tg.gone = (grouped.chat,)
    assert grouped.run("doctor") == 1 and "modelvault.py group" in capsys.readouterr().out


def test_a_change_made_while_the_list_is_being_sent_is_not_lost(grouped, monkeypatch):
    grouped.run("owner/tiny", "--yes", "--category", "chat")
    real, late = mv_group.card_text, ["vision"]

    def text(db, repo):
        said = real(db, repo)
        if late:
            with db:
                mv_categories.put(db, repo, late.pop(), False)
        return said
    monkeypatch.setattr(mv_group, "card_text", text)
    grouped.run("category", 1, "audio")
    assert "CATEGORY vision" in cards(grouped.group)[0].raw_text


def test_a_second_version_gets_on_the_other_pcs_card(two):
    two.run("owner/tiny", "--yes", "--category", "chat")
    two.second()
    two.run("sync")
    two.hub.repos["owner/tiny"].commit = "d" * 40
    two.run("owner/tiny", "--yes")
    [card] = cards(two.group)
    assert card.raw_text.count("\nVersion ") == 2 and "CATEGORY chat" in card.raw_text

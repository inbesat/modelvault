"""Runs the transfer code through the real Telethon library, with a pretend server
below it. Catches wrong use of Telethon; says nothing about the real Telegram."""
import asyncio
import hashlib
import inspect
import json
import logging
from datetime import datetime, timezone

import pytest
from telethon import TelegramClient, errors, functions, types, utils
from telethon.sessions import MemorySession

import modelvault as mv
import mv_sync
from conftest import blob

CHANNEL_ID = 12345
PEER = utils.get_peer_id(types.PeerChannel(CHANNEL_ID))


class Server:
    def __init__(self):
        self.blocks, self.documents, self.past_end, self.captions = {}, {}, 0, {}

    async def call(self, _sender, request, ordered=False, flood_sleep_threshold=None):
        if isinstance(request, list):
            return [await self.call(_sender, r) for r in request]
        await request.resolve(self.client, utils)
        if isinstance(request, (functions.upload.SaveBigFilePartRequest, functions.upload.SaveFilePartRequest)):
            self.blocks.setdefault(request.file_id, {})[request.file_part] = bytes(request.bytes)
            return True
        if isinstance(request, functions.messages.SendMediaRequest):
            handle = request.media.file
            got = self.blocks.pop(handle.id)
            mid = len(self.documents) + 1
            self.documents[mid] = b"".join(got[i] for i in range(handle.parts))
            return types.Updates(
                updates=[types.UpdateMessageID(mid, request.random_id),
                         types.UpdateNewChannelMessage(self.message(mid, request.message), 1, 1)],
                users=[], chats=[], date=None, seq=0)
        if isinstance(request, functions.channels.GetMessagesRequest):
            found = [self.message(i.id) if i.id in self.documents else types.MessageEmpty(i.id)
                     for i in request.id]
            return types.messages.ChannelMessages(1, len(found), found, [], [], [])
        if isinstance(request, functions.messages.SearchRequest):
            assert request.q == "MANIFEST"
            ids = [i for i in sorted(self.documents, reverse=True) if not request.offset_id or i < request.offset_id]
            found = [self.message(i, self.captions.get(i, "")) for i in ids[:request.limit]]
            return types.messages.ChannelMessages(1, len(self.documents), found, [], [], [])
        if isinstance(request, functions.upload.GetFileRequest):
            data = self.documents[request.location.id]
            self.past_end += request.offset >= len(data)
            return types.upload.File(types.storage.FileUnknown(), 0,
                                     data[request.offset:request.offset + request.limit])
        if isinstance(request, functions.channels.DeleteMessagesRequest):
            for i in request.id:
                self.documents.pop(i)
            return types.messages.AffectedMessages(1, 1)
        raise AssertionError(f"unexpected request {type(request).__name__}")

    def message(self, mid, text=""):
        when = datetime.now(timezone.utc)
        document = types.Document(mid, 1, b"ref", when, "application/octet-stream",
                                  len(self.documents[mid]), 2, [types.DocumentAttributeFilename("x")])
        return types.Message(mid, types.PeerChannel(CHANNEL_ID), when, text,
                             media=types.MessageMediaDocument(document=document))


def run(job):
    async def main():
        server = Server()
        session = MemorySession()
        session.set_dc(2, "127.0.0.1", 443)
        session._entities.add((PEER, 99, None, None, "vault"))
        client = TelegramClient(session, 1, "fake")
        client._call, server.client = server.call, client
        return await job(client, server)
    return asyncio.run(main())


def upload(client, data, part_size):
    whole = mv.FileHash(len(data))
    whole.update(data)
    f = {"path": "w.gguf", "size": len(data), "part_size": part_size,
         "sha256": whole.sha.hexdigest(), "git_sha1": None}
    parts = []

    async def read(offset, length):
        yield data[offset:offset + length]

    async def go():
        assert await mv.upload_file(client, PEER, read, f, "label", mv.Progress(len(data), "x"), set(),
                                    lambda idx, off, n, sha, mid: parts.append(
                                        {"idx": idx, "offset": off, "size": n, "sha256": sha, "message_id": mid}))
        return parts
    return go()


def test_round_trip_through_real_telethon():
    data = blob(25 * mv.BLOCK + 77)            # a part over 10 MB and a small one, so both upload calls run

    async def job(client, server):
        parts = await upload(client, data, 24 * mv.BLOCK)
        messages = await mv.get_part_messages(client, PEER, parts)
        progress, back = mv.Progress(len(data), "x"), b""
        for p in parts:
            async for piece in mv.read_part(client, messages[p["message_id"]], p, progress):
                back += piece
        assert len(parts) == 2 and back == data
        await client.delete_messages(PEER, [p["message_id"] for p in parts])
        assert server.documents == {}
    run(job)


def test_continuing_a_download_never_reads_past_the_end(tmp_path):
    data = blob(4 * mv.BLOCK)

    async def job(client, server):
        [part] = await upload(client, data, 4 * mv.BLOCK)
        message = (await mv.get_part_messages(client, PEER, [part]))[part["message_id"]]
        target = tmp_path / "w.gguf"
        target.write_bytes(data[:mv.BLOCK + 100])
        with open(target, "r+b") as out:
            progress = mv.Progress(len(data), "x")
            await mv.restore_part(lambda start, sha: mv.read_part(client, message, part, progress, start, sha),
                                  part, out, mv.FileHash(len(data)), progress)
        assert target.read_bytes() == data
        assert server.past_end == 0
    run(job)


def test_manifests_are_found_through_real_telethon():
    manifest = {"modelvault": 1, "repo": "owner/tiny", "commit": "c" * 40, "license": None, "channel": PEER,
                "created": "2026-12-27T10:00:00+00:00",
                "files": [{"path": "a.txt", "size": 3, "sha256": "a" * 64, "git_sha1": None, "part_size": mv.BLOCK,
                           "parts": [{"idx": 0, "offset": 0, "size": 3, "sha256": "a" * 64, "message_id": 7}]}]}

    async def job(client, server):
        server.documents = {i: b"weights" for i in range(1, 251)}      # more than one page of results
        for mid in (3, 240):
            server.documents[mid] = json.dumps({**manifest, "license": str(mid)}).encode()
            server.captions[mid] = "MANIFEST owner/tiny @ cccccccccccc\nKeep this message."
        found, skipped = await mv_sync.channel_manifests(client, PEER)
        assert [(mid, d["license"]) for mid, d in found] == [(3, "3"), (240, "240")] and skipped == 0
    run(job)


# ---------------------------------------------------------------- when Telegram is slow

def ask_slow_telegram(monkeypatch, failures):
    """One request through Telethon's own retries, to a server that times out this many times first."""
    async def job():
        client, asked = TelegramClient(MemorySession(), 1, "hash", **mv.CLIENT), []

        class Sender:
            def send(self, request, ordered=False):
                asked.append(request)
                answer = asyncio.get_running_loop().create_future()
                if len(asked) <= failures:
                    answer.set_exception(errors.TimedoutError(request))
                else:
                    answer.set_result(types.upload.File(types.storage.FileUnknown(), 0, b"data"))
                return answer
        request = functions.upload.GetFileRequest(types.InputDocumentFileLocation(1, 1, b"", ""), 0, 4096)
        return (await client._call(Sender(), request)).bytes
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _seconds: real(0))
    return asyncio.run(job())


def test_a_slow_telegram_is_counted_instead_of_printed(monkeypatch, caplog):
    before = mv.SLOW.times
    assert ask_slow_telegram(monkeypatch, 3) == b"data"
    assert mv.SLOW.times == before + 3
    assert "internal issues" not in caplog.text


def test_other_telegram_trouble_is_still_printed(caplog):
    log = logging.getLogger("telethon.client.users")
    log.warning("Telegram is having internal issues %s: %s", "RpcCallFailError", "Telegram is having internal issues")
    log.warning("Something else")
    assert "RpcCallFailError" in caplog.text and "Something else" in caplog.text


def test_a_telegram_that_stays_slow_ends_in_an_error_modelvault_knows(monkeypatch):
    with pytest.raises(errors.TimedOutError):
        ask_slow_telegram(monkeypatch, 1000)


# ---------------------------------------------------------------- the storage group

GROUP_ID = 777
GROUP = utils.get_peer_id(types.PeerChannel(GROUP_ID))


class GroupServer(Server):
    """Answers what making and using the storage group asks, with real Telegram objects both ways."""

    def __init__(self):
        super().__init__()
        self.made, self.topics, self.sent, self.asked = False, {1: "General"}, {}, []

    def entity(self):
        return types.Channel(id=GROUP_ID, title="ModelVault storage", photo=types.ChatPhotoEmpty(), date=None, creator=True,
                             megagroup=True, forum=True, access_hash=5)

    def said(self, mid):
        text, topic, data = self.sent[mid]
        when = datetime.now(timezone.utc)
        media = types.MessageMediaDocument(document=types.Document(mid, 1, b"ref", when, "x/y", len(data), 2, [])) if data is not None else None
        reply = types.MessageReplyHeader(forum_topic=True, reply_to_msg_id=topic) if topic else None
        return types.Message(mid, types.PeerChannel(GROUP_ID), when, text, out=True, media=media, reply_to=reply)

    def keep(self, request, text, data=None):
        topic = request.reply_to.reply_to_msg_id if request.reply_to else None
        assert topic is None or topic in self.topics
        mid = max(self.sent, default=1) + 1
        self.sent[mid] = (text, topic, data)
        if data is not None:
            self.documents[mid] = data
        return self.updates(types.UpdateMessageID(mid, request.random_id), types.UpdateNewChannelMessage(self.said(mid), 1, 1))

    def topic(self, number):
        given = {name: 0 for name, p in inspect.signature(types.ForumTopic.__init__).parameters.items()
                 if name != "self" and p.default is p.empty}
        return types.ForumTopic(**{**given, "id": number, "title": self.topics[number]})

    @staticmethod
    def updates(*found):
        return types.Updates(updates=list(found), users=[], chats=[], date=None, seq=0)

    async def call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        f = functions
        if isinstance(request, list) or type(request).__module__.endswith("upload"):
            return await super().call(sender, request)
        await request.resolve(self.client, utils)
        assert bytes(request), "Telegram could read this"
        self.asked.append(type(request).__name__)
        if isinstance(request, f.messages.GetDialogsRequest):
            chats = [self.entity()] if self.made else []
            dialogs = [types.Dialog(types.PeerChannel(GROUP_ID), 0, 0, 0, 0, 0, 0, 0, types.PeerNotifySettings())] if self.made else []
            return types.messages.Dialogs(dialogs, [], chats, [])
        if isinstance(request, f.channels.CreateChannelRequest):
            self.made = True
            return types.Updates(updates=[], users=[], chats=[self.entity()], date=None, seq=0)
        if isinstance(request, f.channels.GetChannelsRequest):
            return types.messages.Chats([self.entity()])
        if isinstance(request, f.messages.CreateForumTopicRequest):
            mid = max([*self.sent, *self.topics]) + 1
            self.sent[mid] = ("", None, None)
            self.topics[mid] = request.title
            return self.updates(types.UpdateMessageID(mid, request.random_id))
        if isinstance(request, f.messages.GetForumTopicsByIDRequest):
            return types.messages.ForumTopics(len(request.topics), [
                types.ForumTopicDeleted(t) if t not in self.topics else self.topic(t) for t in request.topics], [], [], [], 1)
        if isinstance(request, f.messages.SendMessageRequest):
            return self.keep(request, request.message)
        if isinstance(request, f.messages.SendMediaRequest):
            handle = request.media.file
            got = self.blocks.pop(handle.id)
            return self.keep(request, request.message, b"".join(got[i] for i in range(handle.parts)))
        if isinstance(request, f.messages.EditMessageRequest):
            text, topic, data = self.sent[request.id]
            if text == request.message:
                raise errors.MessageNotModifiedError(request)
            self.sent[request.id] = (request.message, topic, data)
            return self.updates(types.UpdateEditChannelMessage(self.said(request.id), 1, 1))
        if isinstance(request, f.messages.SearchRequest):
            found = [self.said(i) for i in sorted(self.sent, reverse=True) if request.q in self.sent[i][0]
                     and (not request.offset_id or i < request.offset_id)]
            return types.messages.ChannelMessages(1, len(found), found, [], [self.entity()], [])
        if isinstance(request, f.channels.GetMessagesRequest):
            found = [self.said(i.id) for i in request.id]
            return types.messages.ChannelMessages(1, len(found), found, [], [self.entity()], [])
        if isinstance(request, f.messages.ExportChatInviteRequest):
            return types.ChatInviteExported("https://t.me/+abc", 1, datetime.now(timezone.utc), usage_limit=request.usage_limit)
        if isinstance(request, f.channels.TogglePreHistoryHiddenRequest):
            raise errors.ChatNotModifiedError(request)
        if isinstance(request, f.messages.EditForumTopicRequest) and request.topic_id == 1:
            raise errors.BadRequestError(request, "TOPIC_NOT_MODIFIED")
        if isinstance(request, (f.messages.EditForumTopicRequest, f.messages.EditChatDefaultBannedRightsRequest)):
            return self.updates()
        raise AssertionError(f"unexpected request {type(request).__name__}")


def test_the_storage_group_through_real_telethon(vault):
    import mv_categories
    import mv_group
    cfg = {"channel": PEER}
    server = GroupServer()

    async def client_for(server):
        session = MemorySession()
        session.set_dc(2, "127.0.0.1", 443)
        client = TelegramClient(session, 1, "fake")
        client._call, server.client = server.call, client
        return client

    async def main():
        db = mv.open_db()
        client = await client_for(server)
        assert await mv_group.look(client, db, cfg) is None
        assert await mv_group.build(client, db, cfg) == "https://t.me/+abc"
        group = mv_group.saved(db, cfg)
        assert group.chat == GROUP and list(server.topics.values()) == ["General", *mv_group.TOPICS.values()]
        assert mv_group.read_marker(server.sent[group.marker][0], PEER) == group.topics

        with db:
            db.execute("INSERT INTO models VALUES(1,'a/b',?,NULL,?,'2026-12-29T10:00:00+00:00','stored',NULL,NULL)", ("c" * 40, GROUP))
            mv_categories.put(db, "a/b", "coding", False)
        m = mv.find_model(db, "1")
        assert await mv_group.destination(client, db, cfg) == GROUP
        topic = await mv_group.place(client, db, cfg, m)
        assert server.topics[topic] == "Coding"
        data, parts = blob(mv.BLOCK), []

        async def read(offset, length):
            yield data[offset:offset + length]
        f = {"path": "w.gguf", "size": len(data), "part_size": mv.BLOCK, "sha256": hashlib.sha256(data).hexdigest(),
             "git_sha1": None}
        await mv.upload_file(client, GROUP, read, f, "label", mv.Progress(len(data), "x"), set(),
                             lambda i, o, n, sha, mid: parts.append({"message_id": mid, "size": n}), topic)
        [message] = (await mv.get_part_messages(client, GROUP, parts)).values()
        assert mv_group.topic_in(message) == topic
        await mv_group.update_cards(client, db, group)
        assert await mv_group.read_cards(client, db, group) == 0
        with db:
            mv_categories.put(db, "a/b", "audio", True)
        await mv_group.update_cards(client, db, group)
        assert await mv_group.problem(client, cfg) == ""

        # Another PC: a new login and an empty list.
        with db:
            db.execute("DELETE FROM local_identity WHERE key='storage_group'")
            db.execute("DELETE FROM cards")
            db.execute("DELETE FROM categories")
        second = await client_for(server)
        assert await mv_group.known(second, db, cfg) == group
        assert await mv_group.read_cards(second, db, group) == 1
        assert mv_categories.get(db, "a/b")["category"] == "audio"
        await mv_group.build(second, db, cfg)
        assert len(server.topics) == 1 + len(mv_group.TOPICS), "running it again makes nothing twice"

        # A login that has not seen the list of chats yet.
        third = await client_for(server)
        await mv_group.meet(third, cfg)
        assert (await third.get_input_entity(GROUP)).channel_id == GROUP_ID
        db.close()
    asyncio.run(main())


# ---------------------------------------------------------------- parallel streaming & sender pool

def test_parallel_download_reorders_out_of_order_blocks_and_retries(monkeypatch):
    data = blob(8 * mv.BLOCK + 123, seed=7)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: real_sleep(0))

    async def job(client, server):
        [part] = await upload(client, data, len(data))
        message = (await mv.get_part_messages(client, PEER, [part]))[part["message_id"]]
        in_flight = max_in_flight = 0
        dropped_once = False
        real_call = server.call

        async def jumbled_call(sender, request, ordered=False, flood_sleep_threshold=None):
            nonlocal in_flight, max_in_flight, dropped_once
            if isinstance(request, functions.upload.GetFileRequest):
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                try:
                    if request.offset == 2 * mv.BLOCK and not dropped_once:
                        dropped_once = True
                        raise ConnectionError("transient block drop")
                    # Delay earlier blocks more so responses arrive out of order.
                    delay_steps = max(0, 4 - request.offset // mv.BLOCK)
                    for _ in range(delay_steps):
                        await real_sleep(0)
                    return await real_call(sender, request, ordered, flood_sleep_threshold)
                finally:
                    in_flight -= 1
            return await real_call(sender, request, ordered, flood_sleep_threshold)

        client._call = jumbled_call
        progress, back = mv.Progress(len(data), "x"), bytearray()
        async for piece in mv.read_part(client, message, part, progress):
            back += piece
        assert bytes(back) == data
        assert dropped_once
        assert 1 < max_in_flight <= mv.IN_FLIGHT
        assert server.past_end == 0

    run(job)


def test_sender_pool_round_robin_backoff_and_cleanup(monkeypatch):
    async def job():
        session = MemorySession()
        session.set_dc(2, "127.0.0.1", 443)
        session.auth_key = b"k" * 256
        client = TelegramClient(session, 1, "fake")

        class FakeSender:
            def __init__(self, name):
                self.name = name
                self.disconnected = False

            async def disconnect(self):
                self.disconnected = True

        primary = FakeSender("primary")
        extras = [FakeSender("extra-1"), FakeSender("extra-2")]
        opened = list(extras)
        seen = []

        client._sender = primary
        monkeypatch.setattr(client, "is_connected", lambda: True)

        async def fake_call(sender, request):
            seen.append((sender.name, request))
            return True

        client._call = fake_call
        pool = mv.SenderPool(client, count=3)

        async def fake_open(_dc_id):
            return opened.pop(0)

        monkeypatch.setattr(pool, "_open_same_dc", fake_open)

        async with pool:
            for i in range(6):
                await pool.call(f"r{i}")
            pool.back_off()
            for i in range(3):
                await pool.call(f"after{i}")

        assert [s for s, _ in seen[:6]] == ["primary", "extra-1", "extra-2", "primary", "extra-1", "extra-2"]
        assert [s for s, _ in seen[6:]] == ["primary", "primary", "primary"]
        assert not primary.disconnected
        assert all(s.disconnected for s in extras)

    asyncio.run(job())


def test_upload_part_propagates_reader_error_cleanly():
    async def job(client, _server):
        async def broken_read(_offset, _length):
            yield b"x" * mv.BLOCK
            raise mv.SourceError("hub dropped")

        with pytest.raises(mv.SourceError, match="hub dropped"):
            await mv.upload_part(client, PEER, broken_read, 0, 2 * mv.BLOCK,
                                 "w.gguf", "cap", mv.Progress(2 * mv.BLOCK, "x"), mv.FileHash(2 * mv.BLOCK))

    run(job)

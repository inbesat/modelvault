"""Runs the transfer code through the real Telethon library, with a pretend server
below it. Catches wrong use of Telethon; says nothing about the real Telegram."""
import asyncio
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

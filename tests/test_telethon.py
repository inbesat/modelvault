"""Runs the transfer code through the real Telethon library, with a pretend server
below it. Catches wrong use of Telethon; says nothing about the real Telegram."""
import asyncio
from datetime import datetime, timezone

from telethon import TelegramClient, functions, types, utils
from telethon.sessions import MemorySession

import modelvault as mv
from conftest import blob

CHANNEL_ID = 12345
PEER = utils.get_peer_id(types.PeerChannel(CHANNEL_ID))


class Server:
    def __init__(self):
        self.blocks, self.documents, self.past_end = {}, {}, 0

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

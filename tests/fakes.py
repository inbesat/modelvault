"""Stand-ins for Telegram and Hugging Face. Passing against these proves nothing
about the real services, only about ModelVault's own logic."""
import asyncio
import hashlib
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx2
from telethon import errors, functions, types, utils

import modelvault as mv

yield_to_loop = asyncio.sleep


class FakeTelegram:
    """One channel, and any private groups made next to it. Enforces the documented upload rules and can be told to fail."""

    def __init__(self):
        self.messages = {}
        self.groups = {}              # chat id -> FakeGroup
        self.is_bot = False
        self.refuse = {}              # request class -> error to raise
        self.asked = []               # every request that wasn't an upload block
        self.uploads = {}
        self.blocks_seen = 0
        self.max_in_flight = self.in_flight = 0
        self.drop_blocks = set()      # block numbers that fail once with a lost connection
        self.flood_at = None          # block number that triggers a long flood wait
        self.offline_from = None      # every block from this number on fails
        self.cut_downloads = []       # chunks to deliver before each download breaks
        self.download_offsets = []
        self.replay = None            # regenerate content instead of keeping it in memory

    def client(self):
        return FakeClient(self)

    def box(self, chat):
        """The messages of a chat. Anything that isn't a group is the channel."""
        chat = utils.get_peer_id(chat) if not isinstance(chat, int) else chat
        if chat in self.groups:
            return self.groups[chat].messages
        if chat in self.gone:
            raise errors.ChannelPrivateError(None)
        return self.messages

    gone = ()                         # ids of deleted groups

    def corrupt(self, message_id, chat=0):
        m = self.box(chat)[message_id]
        m.data = bytes([m.data[0] ^ 0xFF]) + m.data[1:]


class FakeGroup:
    """A group with topics. A topic is the message that opened it, like in Telegram."""

    def __init__(self, number, title, forum=True):
        self.entity = types.Channel(id=number, title=title, photo=None, date=None, creator=True, megagroup=True,
                                    forum=forum, access_hash=1)
        self.messages, self.topics, self.next_id = {}, {1: SimpleNamespace(title="General", closed=False)}, 2
        self.links, self.rights, self.history_hidden = 0, None, True

    def add(self, text, topic=None, out=True, **more):
        assert topic is None or topic in self.topics, "posted in a topic that doesn't exist"
        mid, self.next_id = self.next_id, self.next_id + 1
        reply = SimpleNamespace(forum_topic=True, reply_to_msg_id=topic, reply_to_top_id=None) if topic else None
        self.messages[mid] = SimpleNamespace(**{"id": mid, "raw_text": text, "caption": text, "document": None, "data": None,
                                                "name": None, "out": out, "reply_to": reply, **more})
        return self.messages[mid]

    def drop_topic(self, topic):
        """Deleting a topic in Telegram deletes everything in it."""
        del self.topics[topic]
        self.messages = {i: m for i, m in self.messages.items() if not (m.reply_to and m.reply_to.reply_to_msg_id == topic)}

    def titled(self, title):
        return next(i for i, t in self.topics.items() if t.title == title)


class FakeClient:
    def __init__(self, tg):
        self.tg = tg
        self.connected = True

    def group(self, peer):
        chat = utils.get_peer_id(peer)
        if chat not in self.tg.groups:
            raise errors.ChannelPrivateError(None)
        return self.tg.groups[chat]

    async def about_groups(self, r):
        tg, f = self.tg, functions
        tg.asked.append(type(r).__name__)
        if type(r) in tg.refuse:
            raise tg.refuse[type(r)]
        if isinstance(r, f.channels.CreateChannelRequest):
            if tg.is_bot:
                raise errors.BotMethodInvalidError(r)
            assert r.megagroup and not r.broadcast
            group = FakeGroup(500 + len(tg.groups), r.title, bool(r.forum))
            tg.groups[utils.get_peer_id(group.entity)] = group
            return SimpleNamespace(chats=[group.entity])
        group = self.group(r.channel if hasattr(r, "channel") else r.peer)
        if isinstance(r, f.messages.CreateForumTopicRequest):
            assert group.entity.forum and r.random_id
            topic = group.add("")
            topic.raw_text = topic.caption = ""
            group.topics[topic.id] = SimpleNamespace(title=r.title, closed=False)
            return types.Updates([types.UpdateMessageID(topic.id, r.random_id)], [], [], None, 0)
        if isinstance(r, f.messages.EditForumTopicRequest):
            if group.topics[r.topic_id].closed == r.closed:
                raise errors.BadRequestError(r, "TOPIC_NOT_MODIFIED")
            group.topics[r.topic_id].closed = r.closed
        elif isinstance(r, f.messages.GetForumTopicsByIDRequest):
            return SimpleNamespace(topics=[SimpleNamespace(id=i, title=group.topics[i].title, closed=group.topics[i].closed)
                                           if i in group.topics else types.ForumTopicDeleted(i) for i in r.topics])
        elif isinstance(r, f.messages.EditChatDefaultBannedRightsRequest):
            group.rights = r.banned_rights
        elif isinstance(r, f.channels.TogglePreHistoryHiddenRequest):
            if group.history_hidden == r.enabled:
                raise errors.ChatNotModifiedError(r)
            group.history_hidden = r.enabled
        elif isinstance(r, f.channels.ToggleForumRequest):
            group.entity.forum = r.enabled
        elif isinstance(r, f.messages.ExportChatInviteRequest):
            group.links += 1
            return SimpleNamespace(link=f"https://t.me/+invite{group.links}")
        else:
            raise AssertionError(f"unexpected request {type(r).__name__}")
        return True

    async def get_me(self):
        return SimpleNamespace(bot=self.tg.is_bot, username="storage", first_name="Storage")

    async def iter_dialogs(self):
        if self.tg.is_bot:
            raise errors.BotMethodInvalidError(None)
        for group in list(self.tg.groups.values()):
            yield SimpleNamespace(entity=group.entity)

    async def get_entity(self, chat):
        if chat not in self.tg.groups and chat not in self.tg.gone:
            return types.Channel(id=1, title="ModelVault", photo=None, date=None, creator=True, broadcast=True)
        return self.group(types.PeerChannel(utils.resolve_id(chat)[0])).entity

    async def send_message(self, chat, text, *, link_preview=True, parse_mode=(), silent=None, reply_to=None):
        assert parse_mode is None and len(text) <= 4096
        if (fail := self.tg.refuse.get("send_message")):
            raise fail
        return self.group(types.PeerChannel(utils.resolve_id(chat)[0])).add(text, reply_to)

    async def edit_message(self, chat, message, text, *, link_preview=True, parse_mode=()):
        assert parse_mode is None
        if (fail := self.tg.refuse.get("edit_message")):
            raise fail
        found = self.tg.box(chat).get(message)
        if found is None:
            raise errors.MessageIdInvalidError(None)
        assert found.out, "only your own messages can be edited"
        if found.raw_text == text:
            raise errors.MessageNotModifiedError(None)
        found.raw_text = found.caption = text
        return found

    async def __call__(self, request):
        tg = self.tg
        if not isinstance(request, (functions.upload.SaveBigFilePartRequest, functions.upload.SaveFilePartRequest)):
            return await self.about_groups(request)
        number, tg.blocks_seen = tg.blocks_seen, tg.blocks_seen + 1
        tg.in_flight += 1
        tg.max_in_flight = max(tg.max_in_flight, tg.in_flight)
        try:
            await yield_to_loop(0)
            if number in tg.drop_blocks or (tg.offline_from is not None and number >= tg.offline_from):
                raise ConnectionError("connection lost")
            if number == tg.flood_at:
                raise errors.FloodWaitError(request, capture=600)
            data = request.bytes
            assert 0 < len(data) <= mv.BLOCK, "Telegram allows at most 512 KB per block"
            if isinstance(request, functions.upload.SaveBigFilePartRequest):
                assert request.file_total_parts <= 4000, "over the free 2 GB limit"
                last = request.file_part == request.file_total_parts - 1
                assert last or len(data) == mv.BLOCK, "only the last block may be short"
            else:
                assert isinstance(request, functions.upload.SaveFilePartRequest)
            kept = len(data) if tg.replay else bytes(data)
            tg.uploads.setdefault(request.file_id, {})[request.file_part] = kept
            return True
        finally:
            tg.in_flight -= 1

    async def send_file(self, channel, file, caption="", reply_to=None, **_kw):
        tg = self.tg
        if isinstance(file, types.InputMediaUploadedDocument):
            handle, name = file.file, file.attributes[0].file_name
            got = tg.uploads.pop(handle.id)
            assert sorted(got) == list(range(handle.parts)), "blocks are missing"
            pieces = [got[i] for i in range(handle.parts)]
            size = sum(pieces) if tg.replay else sum(map(len, pieces))
            data = None if tg.replay else b"".join(pieces)
            if isinstance(handle, types.InputFile):
                assert size <= mv.SMALL_LIMIT
                assert tg.replay or handle.md5_checksum == hashlib.md5(data).hexdigest()
        else:
            data, name = file.read(), file.name
            size = len(data)
        if channel in tg.groups:
            group = tg.groups[channel]
            if reply_to is not None and reply_to not in group.topics:
                raise errors.TopicDeletedError(None)
            return group.add(caption, reply_to, name=name, data=data, document=SimpleNamespace(size=size))
        assert reply_to is None, "a channel has no topics"
        mid = max(tg.messages, default=100) + 1
        tg.messages[mid] = SimpleNamespace(id=mid, name=name, caption=caption, raw_text=caption, data=data,
                                           document=SimpleNamespace(size=size))
        return tg.messages[mid]

    async def get_messages(self, channel, ids):
        return [self.tg.box(channel).get(i) for i in ids]

    async def iter_messages(self, channel, *, search):
        """Newest first, and whole words only, like Telegram's search."""
        for m in sorted(self.tg.box(channel).values(), key=lambda m: -m.id):
            if search.lower() in re.findall(r"\w+", m.raw_text.lower()):
                yield m

    async def iter_download(self, message, *, offset=0, limit=None, request_size=mv.BLOCK):
        assert offset % 4096 == 0
        tg = self.tg
        tg.download_offsets.append(offset)
        left = tg.cut_downloads.pop(0) if tg.cut_downloads else None
        if message.data is None:
            async for piece in tg.replay(message, offset):
                yield piece
            return
        for pos in range(offset, len(message.data), request_size):
            if left == 0:
                raise ConnectionError("connection lost")
            left = None if left is None else left - 1
            await yield_to_loop(0)
            yield memoryview(message.data)[pos:pos + request_size]

    async def delete_messages(self, channel, ids):
        for i in ids:
            self.tg.box(channel).pop(i, None)

    async def disconnect(self):
        self.connected = False


class FakeHub:
    """Serves repos over a mock transport, with range support and faults."""

    def __init__(self):
        self.repos = {}
        self.cuts = []            # bytes to send before each response breaks
        self.requests = []
        self.offline = False
        self.fail = {}            # repo -> error to raise when asked about it
        self.ignore_ranges = False
        self.used = {}            # repo -> bytes of storage it uses
        self.pending = 0          # how many more readiness checks see an unfinished copy
        self.duplicated = []

    def add(self, repo, files, commit="c" * 40, licence="apache-2.0", gated=False,
            tags=(), downloads=0, private=False):
        self.repos[repo] = SimpleNamespace(files=files, commit=commit, licence=licence, gated=gated,
                                           tags=list(tags), downloads=downloads, private=private)

    def whoami(self):
        return {"name": "me"}

    def duplicate_repo(self, from_id, to_id, private=None, exist_ok=False):
        assert private is True, "a copy must never be public"
        self.duplicated.append((from_id, to_id))
        source = self.repos[from_id]
        self.repos[to_id] = SimpleNamespace(**{**vars(source), "files": dict(source.files), "private": True})

    def list_datasets(self, author=None):
        return iter([])

    def dataset_info(self, repo, expand=None):
        raise AssertionError("no datasets here")

    def list_models(self, search=None, filter=None, sort=None, limit=None, expand=None, author=None):
        if self.offline:
            raise httpx2.ConnectError("no internet")
        if author:
            return iter([SimpleNamespace(id=n, private=r.private) for n, r in self.repos.items()
                         if n.startswith(author + "/")])
        found = [SimpleNamespace(id=name, tags=r.tags, downloads=r.downloads, likes=1, gated=r.gated,
                                 last_modified=datetime(2026, 12, 1, tzinfo=timezone.utc), base_models=None,
                                 siblings=[SimpleNamespace(rfilename=f) for f in r.files])
                 for name, r in self.repos.items()
                 if all(w in name.lower() for w in (search or "").lower().split())
                 and (not filter or filter in r.tags)]
        return iter(sorted(found, key=lambda m: -m.downloads)[:limit])

    def model_info(self, repo, revision=None, files_metadata=False, expand=None):
        if self.offline:
            raise httpx2.ConnectError("no internet")   # what huggingface_hub 2.8 really raises
        if repo in self.fail:
            raise self.fail[repo]
        r = self.repos.get(repo)
        if not r:
            reply = mv.httpx.Response(401, request=mv.httpx.Request("GET", "https://huggingface.co"))
            raise mv.RepositoryNotFoundError("not found", response=reply)
        if expand:
            return SimpleNamespace(tags=r.tags, used_storage=self.used.get(repo, sum(map(len, r.files.values()))))
        if revision and re.fullmatch("[0-9a-f]{40}", revision) and revision != r.commit:
            reply = mv.httpx.Response(404, request=mv.httpx.Request("GET", "https://huggingface.co"))
            raise mv.RevisionNotFoundError("no such version", response=reply)
        siblings = []
        for path, data in r.files.items():
            is_lfs = len(data) > 1_000_000 or path.endswith((".gguf", ".safetensors"))
            siblings.append(SimpleNamespace(
                rfilename=path, size=len(data),
                lfs=SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()) if is_lfs else None,
                blob_id=hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()))
        return SimpleNamespace(**{"id": repo, "sha": r.commit, "gated": r.gated, "tags": [], "private": r.private,
                                  "card_data": SimpleNamespace(license=r.licence), "siblings": siblings,
                                  **getattr(r, "about", {})})

    def handle(self, request):
        self.requests.append(request)
        owner, name, _resolve, _commit, path = request.url.path.lstrip("/").split("/", 4)
        r = self.repos.get(f"{owner}/{name}")
        if not r or path not in r.files:
            return mv.httpx.Response(404)
        if self.pending and r.private:
            self.pending -= 1
            return mv.httpx.Response(404)
        data = r.files[path]
        first, last = request.headers["range"].removeprefix("bytes=").split("-")
        if self.ignore_ranges:
            return mv.httpx.Response(200, content=data)
        last = min(int(last), len(data) - 1)
        body = data[int(first):int(last) + 1]
        cut = self.cuts.pop(0) if self.cuts else None

        async def stream():
            for pos in range(0, len(body), 100_000):
                if cut is not None and pos >= cut:
                    raise mv.httpx.ReadError("connection reset")
                yield body[pos:pos + 100_000]
        return mv.httpx.Response(206, content=stream(),
                                 headers={"content-range": f"bytes {first}-{last}/{len(data)}"})

"""Shared synthetic data and assertion helpers for Phase 1 catalogue tests."""
import hashlib
from types import SimpleNamespace

EMPTY_PARTS = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"

# The exact manifest v2 fixture published in docs/architecture/MANIFEST_V2.md.
FIXTURE_PARTS_SHA = "1baba72e087505e7e34ea011cd42f4171f5453651636c22867ebe9f679908dee"
FIXTURE_INVENTORY_SHA = "40b6e1a12d15266d68782a9e9e87e4008f10ce1ec62e0590a641dd3ae41a7973"
FIXTURE_MANIFEST_SHA = "7f88feb0b9816a321aa20d516ce654c4f1af7fa72be6cc229fbc75d62e5c7d9e"

FIXTURE_DOC = {
    "manifest_version": 2,
    "archive_id": "9f1c2d3e-4a5b-4c6d-8e7f-0123456789ab",
    "inventory_sha256": FIXTURE_INVENTORY_SHA,
    "created_at": "2026-12-27T12:00:00+00:00",
    "source": {
        "provider": "huggingface",
        "repo": "owner/example",
        "revision": "a" * 40,
        "license": "apache-2.0",
        "gated": False,
    },
    "files": [
        {
            "path": "model.gguf",
            "size": 5,
            "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
            "git_sha1": None,
            "part_size": 4,
            "part_count": 2,
            "parts_sha256": FIXTURE_PARTS_SHA,
            "parts": [
                {"idx": 0, "offset": 0, "size": 4,
                 "sha256": "0ebdc3317b75839f643387d783535adc360ca01f33c75f7c1e7373adcd675c0b"},
                {"idx": 1, "offset": 4, "size": 1,
                 "sha256": "65c74c15a686187bb6bbf9958f494fc6b80068034a659a9ad44991b08c58f2d2"},
            ],
        }
    ],
    "storage": {
        "kind": "telegram",
        "channel": -1001234567890,
        "binding_revision": 1,
        "supersedes_manifest_sha256": None,
        "part_messages": [
            {"path": "model.gguf", "idx": 0, "message_id": 101},
            {"path": "model.gguf", "idx": 1, "message_id": 102},
        ],
    },
}


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def add_tg_message(tg, mid: int, name: str, data: bytes):
    msg = SimpleNamespace(id=mid, name=name, caption="", data=data,
                          document=SimpleNamespace(size=len(data)))
    tg.messages[mid] = msg
    return msg


def walk_keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from walk_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_keys(child)


def walk_ints(value):
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from walk_ints(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_ints(child)


def walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from walk_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_strings(child)

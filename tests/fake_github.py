"""A stand-in for one public GitHub repo and its releases, following GitHub's REST documentation.

Passing against it proves nothing about the real GitHub, only about ModelVault's own logic.
"""
import base64
import hashlib
import json
import re

import modelvault as mv

REPO = "someone/models"
KEY = "github_pat_" + "FAKE" * 10
UPLOAD_LIMIT = 2 * 1024 ** 3


class FakeGitHub:
    def __init__(self):
        self.private = False
        self.files = {}               # path -> bytes. No files means no commits, like a new repo.
        self.commits = []
        self.releases = {}
        self.tags = set()
        self.requests = []
        self.next_id = 1
        self.can_write = True
        self.key = KEY
        self.cut_uploads = 0          # how many uploads break halfway and leave an unfinished asset
        self.lost_answers = 0         # how many uploads finish but lose GitHub's answer
        self.spoil_uploads = 0        # how many uploads arrive damaged
        self.no_digest = 0            # how many times an asset's checksum isn't ready yet
        self.limits = []              # headers of "slow down" answers to give first
        self.beaten = None            # runs just before the next list is saved, like another PC would
        self.offline = False

    def answer(self, status, body=None, **headers):
        return mv.httpx.Response(status, json=body, headers=headers) if body is not None else mv.httpx.Response(status, headers=headers)

    def number(self):
        self.next_id += 1
        return self.next_id

    def view(self, release):
        return {"id": release["id"], "tag_name": release["tag"], "draft": release["draft"],
                "assets": [self.asset(a) for a in release["assets"].values()]}

    def asset(self, a):
        ready = self.no_digest <= 0
        self.no_digest -= 1
        return {"id": a["id"], "name": a["name"], "size": len(a["data"]), "state": a["state"],
                "digest": f"sha256:{hashlib.sha256(a['data']).hexdigest()}" if ready and a["state"] == "uploaded" else None}

    @property
    def listed(self):
        return json.loads(self.files["models.json"])["models"]

    def public(self, tag):
        """What a visitor can download: name -> bytes."""
        [release] = [r for r in self.releases.values() if r["tag"] == tag and not r["draft"]]
        return {a["name"]: a["data"] for a in release["assets"].values()}

    def handle(self, request):
        self.requests.append(request)
        if self.offline:
            raise mv.httpx.ConnectError("no internet")
        if self.limits:
            return self.answer(403, {"message": "slow down"}, **self.limits.pop(0))
        if request.headers.get("authorization") != f"Bearer {self.key}":
            return self.answer(401, {"message": "Bad credentials"})
        root = f"/repos/{REPO}"
        path = request.url.path
        if not (path + "/").startswith(root + "/"):
            return self.answer(404, {"message": "Not Found"})
        path = path.removeprefix(root)
        if request.method != "GET" and not self.can_write:
            return self.answer(403, {"message": "Resource not accessible by personal access token"})
        if request.url.host == "uploads.github.com":
            return self.upload(request, path)
        assert request.url.host == "api.github.com"
        for method, pattern, work in ROUTES:
            if request.method == method and (found := re.fullmatch(pattern, path)):
                return work(self, request, *found.groups())
        raise AssertionError(f"GitHub has no {request.method} {path}")

    def repo(self, _request):
        return self.answer(200, {"full_name": REPO, "private": self.private},
                           **{"github-authentication-token-expiration": "2027-03-28 10:00:00 UTC"})

    def read_file(self, _request, name):
        if name not in self.files:
            return self.answer(404, {"message": "Not Found"})
        data = self.files[name]
        big = len(data) > 1_000_000
        return self.answer(200, {"sha": hashlib.sha1(data).hexdigest(), "size": len(data),
                                 "encoding": "none" if big else "base64",
                                 "content": "" if big else base64.encodebytes(data).decode()})

    def read_blob(self, _request, sha):
        [data] = [d for d in self.files.values() if hashlib.sha1(d).hexdigest() == sha]
        return self.answer(200, {"encoding": "base64", "content": base64.encodebytes(data).decode()})

    def write_file(self, request, name):
        if self.beaten:
            work, self.beaten = self.beaten, None
            work()
        body = json.loads(request.content)
        have = hashlib.sha1(self.files[name]).hexdigest() if name in self.files else None
        if body.get("sha") != have:
            return self.answer(409 if body.get("sha") else 422, {"message": "does not match"})
        self.files[name] = base64.b64decode(body["content"])
        self.commits.append(body)
        return self.answer(200 if have else 201, {})

    def list_releases(self, request):
        page, size = int(request.url.params.get("page", 1)), int(request.url.params.get("per_page", 30))
        rows = sorted(self.releases.values(), key=lambda r: -r["id"])
        return self.answer(200, [self.view(r) for r in rows[(page - 1) * size:page * size]])

    def create_release(self, request):
        body = json.loads(request.content)
        if "tag_name" not in body:
            return self.answer(422, {"message": "Invalid request. \"tag_name\" wasn't supplied."})
        if not self.commits and not self.files:
            return self.answer(422, {"message": "Repository is empty."})
        assert re.fullmatch(r"[A-Za-z0-9][\w-]*", body["tag_name"]), "keep tags simple"
        number = self.number()
        self.releases[number] = {"id": number, "tag": body["tag_name"], "draft": body["draft"], "assets": {}}
        return self.answer(201, self.view(self.releases[number]))

    def edit_release(self, request, number):
        release = self.releases[int(number)]
        release["draft"] = json.loads(request.content)["draft"]
        if not release["draft"]:
            self.tags.add(release["tag"])
        return self.answer(200, self.view(release))

    def delete_release(self, _request, number):
        return self.answer(204 if self.releases.pop(int(number), None) else 404)

    def list_assets(self, request, number):
        page, size = int(request.url.params.get("page", 1)), int(request.url.params.get("per_page", 30))
        rows = list(self.releases[int(number)]["assets"].values())
        return self.answer(200, [self.asset(a) for a in rows[(page - 1) * size:page * size]])

    def delete_asset(self, _request, number):
        for release in self.releases.values():
            if release["assets"].pop(int(number), None):
                return self.answer(204)
        return self.answer(404)

    def delete_tag(self, _request, tag):
        if tag not in self.tags:
            return self.answer(422, {"message": "Reference does not exist"})
        self.tags.remove(tag)
        return self.answer(204)

    def upload(self, request, path):
        number = int(re.fullmatch(r"/releases/(\d+)/assets", path)[1])
        name, data = request.url.params["name"], request.content
        assert request.headers["content-length"] == str(len(data)), "GitHub needs the size first"
        assert "transfer-encoding" not in request.headers
        assert 0 < len(data) < UPLOAD_LIMIT
        assert re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name), "GitHub would rename this file"
        assets = self.releases[number]["assets"]
        if any(a["name"] == name for a in assets.values()):
            return self.answer(422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]})
        assert len(assets) < 1000
        a = {"id": self.number(), "name": name, "data": data, "state": "uploaded"}
        assets[a["id"]] = a
        if self.cut_uploads:
            self.cut_uploads -= 1
            a.update(data=data[:len(data) // 2], state="starter")
            raise mv.httpx.WriteError("connection reset")
        if self.lost_answers:
            self.lost_answers -= 1
            raise mv.httpx.ReadError("connection reset")
        if self.spoil_uploads:
            self.spoil_uploads -= 1
            a["data"] = bytes([data[0] ^ 0xFF]) + data[1:]
        return self.answer(201, self.asset(a))


ROUTES = [
    ("GET", "", FakeGitHub.repo),
    ("GET", r"/contents/([\w.]+)", FakeGitHub.read_file),
    ("PUT", r"/contents/([\w.]+)", FakeGitHub.write_file),
    ("GET", r"/git/blobs/(\w+)", FakeGitHub.read_blob),
    ("DELETE", r"/git/refs/tags/([\w-]+)", FakeGitHub.delete_tag),
    ("GET", "/releases", FakeGitHub.list_releases),
    ("POST", "/releases", FakeGitHub.create_release),
    ("PATCH", r"/releases/(\d+)", FakeGitHub.edit_release),
    ("DELETE", r"/releases/(\d+)", FakeGitHub.delete_release),
    ("GET", r"/releases/(\d+)/assets", FakeGitHub.list_assets),
    ("DELETE", r"/releases/assets/(\d+)", FakeGitHub.delete_asset),
]

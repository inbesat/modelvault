"""Several archives of the same model: what changed between them, and which one to restore."""
from __future__ import annotations

import modelvault as mv
import mv_details

FACTS = {"architecture": "architecture", "parameters": "parameters", "context": "context length", "task": "task",
         "base": "base model", "quantized_with": "quantized with", "license": "licence"}


def versions(db, repo: str) -> list:
    """Every archive of a model, oldest first."""
    return db.execute("SELECT * FROM models WHERE repo=? COLLATE NOCASE ORDER BY created, id", (repo,)).fetchall()


def compare(db, a, b) -> dict:
    """What is different in archive `b`, seen from archive `a`."""
    before = {f["path"]: f for f in mv.model_files(db, a["id"])}
    after = {f["path"]: f for f in mv.model_files(db, b["id"])}

    def row(f):
        return {"path": mv.shown(f["path"]), "size": f["size"]}

    def same(x, y):
        if x["size"] != y["size"]:
            return False
        for name in ("sha256", "git_sha1"):
            if x[name] and y[name]:
                return x[name] == y[name]
        return False         # nothing to compare them by, so don't call them the same
    both = sorted(before.keys() & after.keys())
    old, new = ({**mv_details.known(db, m), "license": m["license"]} for m in (a, b))
    old, new = ({**d["facts"], "license": d["license"], "card": d["card"]} for d in (old, new))
    return {"from": a["id"], "to": b["id"], "same_revision": a["commit_id"] == b["commit_id"],
            "added": [row(after[p]) for p in sorted(after.keys() - before.keys())],
            "removed": [row(before[p]) for p in sorted(before.keys() - after.keys())],
            "changed": [{**row(after[p]), "was": before[p]["size"]} for p in both if not same(before[p], after[p])],
            "same": len([p for p in both if same(before[p], after[p])]),
            "facts": [{"name": label, "was": old.get(name), "now": new.get(name)} for name, label in FACTS.items()
                      if old.get(name) != new.get(name)],
            # Unknown when either card wasn't saved.
            "card_changed": None if old["card"] is None or new["card"] is None else old["card"] != new["card"]}


def upstream(db, m) -> dict:
    """What checks of the original found: the last answer, and since when it has been the same."""
    rows = db.execute("SELECT * FROM upstream_checks WHERE repo=? AND commit_id=? ORDER BY id",
                      (m["repo"], m["commit_id"])).fetchall()
    clear = [r for r in rows if r["state"] not in ("rate_limited", "network_error", "unknown")]
    if not rows:
        return {"state": "unknown", "detail": "never checked", "at": None, "since": None, "times": 0, "last_seen": None, "failed": None}
    last, times = clear[-1] if clear else None, 0
    since = None
    for r in reversed(clear):
        if r["state"] != last["state"]:
            break
        since, times = r["checked_at"], times + 1
    online = [r["checked_at"] for r in clear if r["state"] in ("available", "changed", "gated")]
    tried = rows[-1]
    # A check that didn't work says nothing about the model, so it is reported beside the last clear answer.
    failed = {"state": tried["state"], "at": tried["checked_at"]} if not last or tried["id"] != last["id"] else None
    return {"state": last["state"] if last else "unknown", "detail": mv.shown(last["detail"] or "") if last else "",
            "at": last["checked_at"] if last else None, "since": since, "times": times,
            "last_seen": online[-1] if online else None, "failed": failed}


def of_model(db, m) -> list[dict]:
    """Every archive of this model, with what an owner needs to choose between them."""
    result = []
    for v in versions(db, m["repo"]):
        files = mv.model_files(db, v["id"])
        runs = db.execute("SELECT r.result, r.finished_at, r.checked_files, r.checked_bytes, r.failure_summary FROM verification_runs r "
                          "JOIN archive_snapshots s ON s.archive_id = r.archive_id WHERE s.model_id=? ORDER BY r.recorded_at, r.rowid",
                          (v["id"],)).fetchall()
        found = mv_details.known(db, v)
        result.append({"id": v["id"], "commit": v["commit_id"], "created": v["created"], "status": v["status"],
                       "verified_at": v["verified_at"], "size": sum(f["size"] for f in files), "files": len(files),
                       "quantizations": found["quantizations"], "formats": found["formats"], "last_changed": found["facts"].get("last_changed"),
                       "upstream": upstream(db, v), "checks": [dict(r) for r in runs]})
    return result


def cmd_versions(args) -> None:
    db = mv.open_db()
    m = mv.find_model(db, args.model)
    print(m["repo"])
    for v in of_model(db, m):
        what = ", ".join(v["quantizations"] or v["formats"]) or "files"
        print(f"{v['id']:>4}  {v['created'][:10]}  version {v['commit'][:12]}  {v['status']:<10}  {mv.human(v['size']):>9}  {what}")
    print("To get one back: python modelvault.py restore <number> <folder>")


def cmd_compare(args) -> None:
    db = mv.open_db()
    a, b = mv.find_model(db, args.first), mv.find_model(db, args.second)
    found = compare(db, a, b)
    print(f"{a['repo']} @ {a['commit_id'][:12]}  ->  {b['repo']} @ {b['commit_id'][:12]}")
    for name in ("added", "removed", "changed"):
        for f in found[name]:
            print(f"  {name:<8} {mv.human(f['size']):>9}  {f['path']}")
    print(f"  {found['same']} files are the same")
    for f in found["facts"]:
        print(f"  {f['name']}: {mv.shown(f['was'] or 'unknown')}  ->  {mv.shown(f['now'] or 'unknown')}")
    if found["card_changed"]:
        print("  the model card changed")

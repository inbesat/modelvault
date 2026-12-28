"""The transfer queue: order, duplicates, dependencies, restarts and two open windows."""
import json
import time
from pathlib import Path

import pytest

import modelvault as mv
import mv_catalogue as mc
import mv_jobs

SCRIPT = '''
import sys, time
sys.path.insert(0, {root!r})
what = sys.argv[1]
if what == "slow":
    try:
        for i in range(400):
            print("\\x1e" + '{{"label": "Working", "done": %d, "total": 400}}' % i, flush=True)
            time.sleep(0.05)
    except KeyboardInterrupt:
        sys.exit(1)
if what == "fail":
    sys.exit(print("It broke. See C:\\\\Users\\\\me\\\\file.bin") or 1)
if what == "break":
    sys.exit(print("Telegram asked for a 7 minute break. Run the same command after that and it will continue.") or 1)
if what == "store":
    print("Stored as number 42: 1 MB sent")
print("did", *sys.argv[1:])
'''


@pytest.fixture
def queue(vault, tmp_path):
    script = tmp_path / "command.py"
    script.write_text(SCRIPT.format(root=str(tmp_path)), "utf-8")
    made = []

    def make():
        made.append(mv_jobs.Queue(script))
        return made[-1]
    q = make()
    q.another = make
    yield q
    for each in made:
        each.close()


def add(q, *argv, **more):
    return q.add(action=argv[0], title=" ".join(argv), argv=list(argv), **more)


def states(q):
    return [j["state"] for j in sorted(q.view()["jobs"], key=lambda j: j["id"])]


def until(check, seconds=20):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def finish(q):
    until(lambda: not q.busy())


def test_commands_run_one_after_another_in_order(queue):
    for name in ("a", "b", "c"):
        add(queue, name)
    until(lambda: "running" in states(queue))
    assert states(queue).count("running") == 1
    finish(queue)
    jobs = sorted(queue.view()["jobs"], key=lambda j: j["id"])
    assert [j["message"] for j in jobs] == ["did a", "did b", "did c"]
    assert jobs[0]["finished_at"] <= jobs[1]["started_at"] <= jobs[2]["started_at"]


def test_the_same_thing_twice_is_refused_until_it_is_over(queue):
    number = add(queue, "slow")
    with pytest.raises(mv_jobs.Refused, match="already"):
        add(queue, "slow")
    with pytest.raises(mv_jobs.Refused):
        queue.refuse_twin(["slow"])
    queue.cancel(number)
    finish(queue)
    assert states(queue) == ["cancelled"]
    add(queue, "slow")


def test_progress_and_stopping(queue):
    number = add(queue, "slow")
    until(lambda: (queue.view()["jobs"][0]["progress"] or {}).get("done", 0) > 2)
    waiting = add(queue, "b")
    queue.cancel(waiting)
    queue.cancel(number)
    finish(queue)
    assert states(queue) == ["cancelled", "cancelled"]
    assert queue.shown(queue.row(waiting))["started_at"] is None


def test_a_check_waits_for_its_download_and_knows_the_number(queue):
    first = add(queue, "store")
    add(queue, "verify", "@stored", after=first)
    finish(queue)
    assert states(queue) == ["done", "done"]
    assert queue.view()["jobs"][0]["message"] == "did verify 42" and queue.view()["jobs"][0]["model_id"] == 42


def test_what_depends_on_a_failure_is_skipped(queue):
    first = add(queue, "fail")
    second = add(queue, "verify", "@stored", after=first)
    add(queue, "b")
    finish(queue)
    assert states(queue) == ["failed", "skipped", "done"]
    with pytest.raises(mv_jobs.Refused, match="before this one"):
        queue.retry(second)


def test_a_failure_can_be_tried_again_and_a_success_cannot(queue):
    number = add(queue, "fail")
    good = add(queue, "b")
    finish(queue)
    again = queue.retry(number)
    finish(queue)
    assert queue.row(again)["retry_of"] == number
    with pytest.raises(mv_jobs.Refused):
        queue.retry(good)
    with pytest.raises(mv_jobs.Refused):
        queue.retry(999)


def test_a_break_telegram_asked_for_holds_the_rest(queue):
    add(queue, "break")
    add(queue, "b")
    finish(queue)
    assert states(queue) == ["failed", "queued"] and "7 minute break" in queue.view()["hold"]
    queue.go_on()
    finish(queue)
    assert states(queue) == ["failed", "done"] and queue.view()["hold"] is None


def test_a_paused_queue_starts_nothing(queue):
    queue.hold("Paused.")
    add(queue, "b")
    finish(queue)
    assert states(queue) == ["queued"]
    queue.go_on()
    finish(queue)
    assert states(queue) == ["done"]


def test_closing_keeps_what_was_waiting_on_hold(queue):
    add(queue, "slow")
    add(queue, "b")
    until(lambda: states(queue) == ["running", "queued"])
    queue.close()
    later = queue.another()
    later.recover()
    assert states(later) == ["interrupted", "queued"] and "closed" in later.view()["hold"]
    later.go_on()
    finish(later)
    assert states(later) == ["interrupted", "done"]


def test_after_a_crash_nothing_is_left_running(queue):
    db = mv.open_db()
    with db:
        for state, name in (("running", "a"), ("queued", "b")):
            db.execute("INSERT INTO jobs(action, title, argv, same_as, origin, state, created_at) VALUES(?,?,?,?,'page',?,'x')",
                       (name, name, json.dumps([name]), name, state))
    db.close()
    queue.recover()
    assert states(queue) == ["interrupted", "queued"] and queue.view()["hold"]


def test_two_windows_never_run_at_the_same_time(queue):
    other = queue.another()
    first = add(queue, "slow")
    until(lambda: "running" in states(queue))
    add(other, "b")
    other.recover()                 # opening another window doesn't touch what is running
    time.sleep(0.5)
    assert states(queue) == ["running", "queued"]
    other.cancel(first)             # any window may stop it
    finish(queue)
    finish(other)
    assert states(queue) == ["cancelled", "done"]


def test_old_transfers_are_forgotten_but_never_waiting_ones(queue, monkeypatch):
    monkeypatch.setattr(mv_jobs, "KEEP", 2)
    for name in ("a", "b", "c", "d"):
        add(queue, name)
        finish(queue)
    queue.hold("Paused.")
    add(queue, "e")
    assert len(queue.view()["jobs"]) == 3


def test_the_log_is_kept(queue):
    number = add(queue, "b")
    finish(queue)
    assert queue.another().shown(queue.row(number), log=True)["log"] == ["did b"]
    assert mc.recall(mv.open_db(), "queue_hold") is None


@pytest.mark.parametrize("text, shown", [
    (r"Restored to C:\Users\Some One\Downloads\x. Every file matches.", "Restored to a folder on this PC. Every file matches."),
    (r"  E:\Model backups\a.gguf", "  a folder on this PC"), (r"\\nas\models isn't connected", "a folder on this PC"),
    ("Verified. All 3 files match.", "Verified. All 3 files match."), ("https://huggingface.co/a/b", "https://huggingface.co/a/b")])
def test_paths_are_taken_out_for_the_website(text, shown):
    assert mv_jobs.without_paths(text) == shown


def test_the_lock_is_free_again_afterwards(tmp_path):
    a, b = mv_jobs.FileLock(tmp_path / "x"), mv_jobs.FileLock(tmp_path / "x")
    assert a.take() and a.take() and not b.take()
    a.give_back()
    assert b.take()
    b.give_back()
    assert Path(tmp_path / "x").exists()


def test_a_second_request_does_not_hide_the_one_that_runs(queue):
    first = add(queue, "slow")
    add(queue, "later", after=first)
    assert queue.current()["id"] == first
    until(lambda: "running" in states(queue))
    assert queue.current()["id"] == first
    queue.cancel(first)


def test_promote_keeps_dependency_and_survives_reopening(queue):
    queue.hold("Paused.")
    first = add(queue, "a")
    store = add(queue, "store")
    check = add(queue, "verify", "@stored", after=store)
    finish(queue)
    with pytest.raises(mv_jobs.Refused):
        queue.promote(check)
    queue.promote(store)
    other = queue.another()
    assert [j["id"] for j in other.view()["jobs"]] == [store, check, first]
    other.go_on()
    finish(other)
    assert states(queue) == ["done"] * 3
    assert queue.row(check)["model_id"] == 42
    assert other.current()["id"] == first
    with pytest.raises(mv_jobs.Refused):
        queue.promote(first)


def test_second_window_sees_actual_active_transfer(queue):
    first = add(queue, "slow")
    until(lambda: "running" in states(queue))
    other = queue.another()
    assert other.current()["id"] == first
    with pytest.raises(mv_jobs.Refused):
        other.pause_upload(first)
    other.stop_current()
    finish(queue)
    assert states(queue) == ["cancelled"]

import json
import os
import subprocess
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

import modelvault as mv
import mv_schedule

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")
HASH = "0123456789abcdef0123456789abcdef"


# ---------------------------------------------------------------- protecting the API hash

def on_disk():
    return mv.CONFIG.read_text("utf-8")


@windows
def test_the_api_hash_is_not_readable_on_disk(vault):
    mv.save_config({"api_id": 1, "api_hash": HASH, "channel": -5})
    assert HASH not in on_disk()
    assert mv.load_config() == {"api_id": 1, "api_hash": HASH, "channel": -5}


@windows
def test_an_older_plain_config_is_protected_on_first_use(vault):
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": HASH, "channel": -5}), "utf-8")
    assert mv.load_config()["api_hash"] == HASH
    assert HASH not in on_disk()
    assert mv.load_config()["api_hash"] == HASH


@windows
def test_a_failed_upgrade_leaves_the_old_config_working(vault, monkeypatch):
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": HASH, "channel": -5}), "utf-8")

    def broken(*_a):
        raise OSError("disk problem")
    monkeypatch.setattr(mv.os, "replace", broken)
    assert mv.load_config()["api_hash"] == HASH
    assert json.loads(on_disk())["api_hash"] == HASH


@windows
def test_a_config_from_another_computer_is_explained(vault, capsys):
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "dpapi:AAAA", "channel": -5}), "utf-8")
    assert vault.run("selftest", "--mb", 1) == 1
    err = capsys.readouterr().err
    assert "setup" in err and "Windows account" in err


@windows
def test_setup_asks_again_when_the_saved_hash_cannot_be_read(vault, monkeypatch):
    mv.CONFIG.write_text(json.dumps({"api_id": 1, "api_hash": "dpapi:AAAA", "channel": -5}), "utf-8")
    assert mv.saved_app() is None


# ---------------------------------------------------------------- daily check

@pytest.fixture
def tasks(vault, monkeypatch):
    """Records schtasks calls. No test may touch the real Task Scheduler."""
    calls, state = [], SimpleNamespace(exists=False, code=0, xml=None)

    def run(argv, **_kw):
        calls.append(argv)
        if "/Query" in argv:
            return subprocess.CompletedProcess(argv, 0 if state.exists else 1, "", "")
        if "/Create" in argv:
            state.xml = open(argv[argv.index("/XML") + 1], encoding="utf-16").read()
            state.exists = state.code == 0
        if "/Delete" in argv:
            state.exists = False
        return subprocess.CompletedProcess(argv, state.code, "", "Access is denied.")
    monkeypatch.setattr(mv_schedule.subprocess, "run", run)
    monkeypatch.setattr(mv_schedule, "on_windows", lambda: True)
    vault.calls, vault.state = calls, state
    return vault


def made(v):
    return [c for c in v.calls if "/Create" in c]


def test_nothing_is_scheduled_unless_the_owner_agrees(tasks, monkeypatch):
    for answer in ("", "n", "what"):
        monkeypatch.setattr("builtins.input", lambda _p, a=answer: a)
        assert tasks.run("schedule") == 0
    assert made(tasks) == []


def test_there_is_no_way_to_skip_the_question(tasks):
    with pytest.raises(SystemExit):
        tasks.run("schedule", "--yes")


def test_the_task_only_runs_the_check(tasks, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert tasks.run("schedule", "--at", "09:30") == 0
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    task = ET.fromstring(tasks.state.xml.split("?>", 1)[1])
    [action] = task.findall(".//t:Exec", ns)
    assert action.find("t:Arguments", ns).text == f'"{mv_schedule.SCRIPT}" check'
    assert action.find("t:Command", ns).text.lower().endswith(("pythonw.exe", "python.exe"))
    assert task.find(".//t:StartBoundary", ns).text.endswith("T09:30:00")
    assert task.find(".//t:RunLevel", ns).text == "LeastPrivilege"
    assert "schedule --remove" in capsys.readouterr().out


def test_a_refusal_from_windows_is_shown(tasks, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    tasks.state.code = 1
    assert tasks.run("schedule") == 1
    assert "Access is denied" in capsys.readouterr().err


def test_removing_the_task(tasks, capsys):
    assert tasks.run("schedule", "--remove") == 0
    assert "no daily check" in capsys.readouterr().out
    tasks.state.exists = True
    assert tasks.run("schedule", "--remove") == 0
    assert not tasks.state.exists


@pytest.mark.parametrize("time", ["25:00", "9", "12:60", "12:00:00", "x"])
def test_bad_times_are_refused(tasks, time):
    with pytest.raises(SystemExit):
        tasks.run("schedule", "--at", time)


def test_other_systems_are_pointed_to_their_own_scheduler(tasks, monkeypatch, capsys):
    monkeypatch.setattr(mv_schedule, "on_windows", lambda: False)
    assert tasks.run("schedule") == 1
    assert "cron" in capsys.readouterr().err


def test_a_check_without_a_console_still_works(archived, monkeypatch):
    monkeypatch.setattr(mv.sys, "stdout", None)
    monkeypatch.setattr(mv.sys, "stderr", None)
    assert archived.run("check") == 0


# ---------------------------------------------------------------- README

def test_the_readme_mentions_every_command():
    text = (mv_schedule.SCRIPT.parent / "README.md").read_text("utf-8")
    assert [c for c in sorted(mv.COMMANDS) if f"modelvault.py {c}" not in text] == []

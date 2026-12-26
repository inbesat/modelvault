"""A daily check of the originals, run by Windows Task Scheduler. Only made if the owner agrees."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import modelvault as mv

SCRIPT = Path(__file__).resolve().parent / "modelvault.py"
TASK = "ModelVault daily check"

# Written as XML because the plain schtasks options can't ask for a missed run to be caught up.
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{description}</Description></RegistrationInfo>
  <Triggers><CalendarTrigger>
    <StartBoundary>{start}</StartBoundary>
    <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
  </CalendarTrigger></Triggers>
  <Principals><Principal id="Author">
    <LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
  </Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec>
    <Command>{command}</Command><Arguments>{arguments}</Arguments><WorkingDirectory>{folder}</WorkingDirectory>
  </Exec></Actions>
</Task>
"""


def on_windows() -> bool:
    return os.name == "nt"


def clock(text: str) -> str:
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
        raise argparse.ArgumentTypeError("use a time like 09:30")
    return text


def task_xml(at: str) -> str:
    quiet = Path(sys.executable).with_name("pythonw.exe")      # doesn't open a window
    return TASK_XML.format(
        description="Checks whether archived models are still on Hugging Face. Uploads and deletes nothing.",
        start=f"{date.today().isoformat()}T{at}:00", folder=escape(str(SCRIPT.parent)),
        command=escape(str(quiet if quiet.exists() else sys.executable)), arguments=escape(f'"{SCRIPT}" check'))


def schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace")


def cmd_schedule(args) -> None:
    if not on_windows():
        raise mv.VaultError("This uses Windows Task Scheduler. On other systems, add "
                            "`python modelvault.py check` to cron.")
    exists = schtasks("/Query", "/TN", TASK).returncode == 0
    if args.remove:
        if exists and (r := schtasks("/Delete", "/TN", TASK, "/F")).returncode:
            raise mv.VaultError(f"Windows didn't remove it: {r.stderr.strip()}")
        print("The daily check is removed." if exists else "There is no daily check to remove.")
        return
    print(f"This {'replaces' if exists else 'adds'} one task in Windows Task Scheduler, called \"{TASK}\".\n"
          f"Every day at {args.at}, or when you next log in after that, it runs `modelvault.py check`.\n"
          "That only asks Hugging Face whether your archived models are still there.")
    if input("Add it? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Nothing was scheduled.")
        return
    handle, name = tempfile.mkstemp(suffix=".xml")
    os.close(handle)
    try:
        Path(name).write_text(task_xml(args.at), "utf-16")
        result = schtasks("/Create", "/TN", TASK, "/XML", name, "/F")
    finally:
        os.unlink(name)
    if result.returncode:
        raise mv.VaultError(f"Windows didn't accept the task: {result.stderr.strip()}")
    print("Done. Results show up in `list`, `history` and on the web page.\n"
          "To remove it: python modelvault.py schedule --remove")

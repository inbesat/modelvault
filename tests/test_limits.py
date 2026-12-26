import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def test_large_transfer_stays_under_the_memory_limit_and_off_the_disk(tmp_path):
    report = tmp_path / "report.json"
    env = os.environ | {"MODELVAULT_HOME": str(tmp_path / "home"),
                        "PYTHONPATH": os.pathsep.join([str(HERE.parent), str(HERE)])}
    subprocess.run([sys.executable, str(HERE / "stream_probe.py"), "400", str(report)],
                   env=env, check=True, capture_output=True, timeout=120)
    cost = json.loads(report.read_text("utf-8"))
    print(cost)
    assert cost["codes"] == [0, 0]
    assert cost["parts"] == 4
    assert cost["peak"] < 200_000_000
    assert cost["written"] < 2_000_000

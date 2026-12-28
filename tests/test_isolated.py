"""Tests and demos must not be able to reach the real vault. This one went wrong once."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import isolated
import modelvault as mv

TESTS = Path(__file__).parent


def test_the_real_folder_and_everything_in_or_around_it_is_refused():
    real = Path.home() / ".modelvault"
    for folder in (real, real / "backups", Path.home(), str(real).upper() if os.name == "nt" else real):
        with pytest.raises(SystemExit, match="real vault"):
            isolated.check(folder)


def test_a_vault_that_was_not_made_for_tests_is_refused(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    with pytest.raises(SystemExit, match="wasn't made for tests"):
        isolated.check(tmp_path)
    assert (tmp_path / "config.json").read_text() == "{}"


def test_the_folder_must_be_chosen_before_modelvault_is_loaded():
    with pytest.raises(SystemExit, match="loaded before"):
        isolated.new_home("late")
    assert not isolated.is_real(mv.HOME)


@pytest.mark.parametrize("name", ["demo_web.py", "demo_site.py"])
def test_every_demo_chooses_its_folder_first(name):
    code = (TESTS / name).read_text("utf-8")
    assert code.index("isolated.new_home(") < code.index("import modelvault")
    assert code.index("import modelvault") < code.index("isolated.check(mv.HOME)") < code.index("if __name__")


def test_the_stand_in_command_line_refuses_a_real_vault(tmp_path):
    """The folder is made to look real, by pointing the home folder at a temporary one."""
    home = tmp_path / ".modelvault"
    env = os.environ | {"USERPROFILE": str(tmp_path), "HOME": str(tmp_path), "MODELVAULT_HOME": str(home)}
    done = subprocess.run([sys.executable, str(TESTS / "fake_cli.py"), "list"], env=env, capture_output=True, text=True)
    assert done.returncode != 0 and "real vault" in done.stderr
    assert not home.exists()


def test_every_demo_and_test_file_can_be_read_by_python():
    for file in Path(__file__).parent.glob("*.py"):
        compile(file.read_text("utf-8"), file.name, "exec")

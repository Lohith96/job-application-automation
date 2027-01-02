"""A friend's Mac had only Python 3.15, which the packages do not support yet."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="start.sh is for Mac and Linux")


def _fake(path, version):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""#!/bin/bash
if [[ "$1" == --version ]]; then echo "Python {version}"; exit; fi
code="${{2/import sys;/import sys; sys.version_info = ({version.replace('.', ', ')});}}"
exec "{sys.executable}" -c "$code"
""")
    path.chmod(0o755)


def _start(tmp_path, *versions):
    """Run start.sh as far as choosing Python. Without npm it stops there."""
    app, tools = tmp_path / "app", tmp_path / "bin"
    app.mkdir()
    # Homebrew's own folders on this machine are not part of the test.
    (app / "start.sh").write_text((ROOT / "start.sh").read_text().replace("/opt/homebrew/opt", "/none").replace("/usr/local/opt", "/none"))
    for name, version in versions:
        _fake(tools / name, version)
    return subprocess.run(["/bin/bash", str(app / "start.sh")], capture_output=True, text=True, env={"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path)})


@pytest.mark.skipif(any(Path(f"/usr/bin/python3.{n}").exists() for n in range(11, 15)) or sys.platform != "darwin", reason="the system has its own Python")
def test_only_a_python_that_is_too_new_says_what_to_install(tmp_path):
    done = _start(tmp_path, ("python3", "3.15.3"))
    assert done.returncode == 1 and "3.15.3" in done.stderr and "python@3.13" in done.stderr


def test_a_supported_python_is_used_when_the_newest_is_too_new(tmp_path):
    done = _start(tmp_path, ("python3", "3.15.3"), ("python3.14", "3.14.1"))
    assert "Using" in done.stdout and "Node.js" in done.stderr


def test_both_launchers_replace_an_environment_made_with_an_unsupported_python():
    assert "SUPPORTED" in (ROOT / "start.sh").read_text().split("if [[ -d .venv ]]")[1].split("rm -rf .venv")[0]
    assert "<= (3, 14)" in (ROOT / "start.bat").read_text().split("if exist .venv")[1].split("rmdir")[0]

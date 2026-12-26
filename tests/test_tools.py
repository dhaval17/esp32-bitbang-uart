"""Helper scripts that need no ESP32."""
import os
import shutil
import stat
import subprocess
import sys

import pytest

from uartkit.decode import decode, frames_to_bytes
from uartkit.signal import synthesize

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n" * 40


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# ---- detect_baud.py ----

def detect_baud(tmp_path, device, captured_at):
    raw = frames_to_bytes(decode(synthesize(TEXT, device), captured_at))
    (tmp_path / "x.log").write_bytes(raw)
    r = subprocess.run([sys.executable, f"{ROOT}/tools/detect_baud.py", str(tmp_path / "x.log"),
                        "--captured-at", str(captured_at)], capture_output=True, text=True)
    return r.stdout + r.stderr


@pytest.mark.parametrize("device", [19200, 9600, 4800])
def test_much_slower_device_is_named_as_such(tmp_path, device):
    out = detect_baud(tmp_path, device, 115200)
    assert "much slower" in out and "19200" in out
    assert "Too little data" not in out


def test_the_suggested_lower_rate_then_works(tmp_path):
    assert "nearest standard rate: 9600" in detect_baud(tmp_path, 9600, 19200)


def test_a_short_capture_is_still_too_little_data(tmp_path):
    (tmp_path / "x.log").write_bytes(b"\x00\x80\xff" * 5)
    r = subprocess.run([sys.executable, f"{ROOT}/tools/detect_baud.py", str(tmp_path / "x.log")],
                       capture_output=True, text=True)
    assert "Too little data" in r.stderr


# ---- install_toolchain.sh ----

ARDUINO_CLI = """#!/usr/bin/env bash
# A stand-in that keeps its config where macOS does.
cfg="$HOME/Library/Arduino15/arduino-cli.yaml"
echo "$*" >> "$HOME/calls"
case "$1 $2" in
  "config init") [ -f "$cfg" ] && { echo "Config file already exists, use --overwrite" >&2; exit 1; }
                 mkdir -p "$(dirname "$cfg")"; touch "$cfg" ;;
esac
"""


def test_toolchain_install_can_be_run_again_on_macos(tmp_path):
    script(tmp_path / "bin" / "arduino-cli", ARDUINO_CLI)
    env = dict(os.environ, HOME=str(tmp_path), PATH=f"{tmp_path}/bin:{os.environ['PATH']}")
    for attempt in (1, 2):
        r = subprocess.run([f"{ROOT}/tools/install_toolchain.sh"], env=env, capture_output=True, text=True)
        assert r.returncode == 0, f"run {attempt}: {r.stdout}{r.stderr}"
    assert (tmp_path / "calls").read_text().count("core install esp32:esp32") == 2


# ---- install_desktop_entry.sh ----

@pytest.fixture
def desktop(tmp_path):
    """Runs the installer with the given folders in front of a bare PATH."""
    sysbin = tmp_path / "sysbin"
    sysbin.mkdir()
    for tool in ("bash", "env", "dirname", "install", "mkdir", "cat", "chmod", "rm"):
        os.symlink(shutil.which(tool), sysbin / tool)

    def install(*path):
        env = dict(os.environ, XDG_DATA_HOME=str(tmp_path / "data"),
                   PATH=":".join([*map(str, path), str(sysbin)]))
        r = subprocess.run([f"{ROOT}/tools/install_desktop_entry.sh"], env=env, capture_output=True, text=True)
        entry = tmp_path / "data" / "applications" / "uartkit.desktop"
        return r, entry.read_text() if entry.exists() else ""
    return install


def test_launcher_uses_the_python_that_has_the_packages(tmp_path, desktop):
    pytest.importorskip("pyqtgraph")
    venv_python = script(tmp_path / "my venv" / "bin" / "python3", f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    r, entry = desktop(venv_python.parent)
    assert r.returncode == 0, r.stderr
    assert f'Exec="{venv_python}" -m uartkit gui' in entry


def test_launcher_is_not_installed_without_the_packages(tmp_path, desktop):
    if os.path.exists(f"{ROOT}/.venv"):
        pytest.skip("this checkout has a .venv, which the installer would use")
    bare = script(tmp_path / "bare" / "python3", "#!/bin/sh\nexit 1\n")
    r, entry = desktop(bare.parent)
    assert r.returncode != 0 and entry == ""
    assert "getting-started.md" in r.stdout + r.stderr

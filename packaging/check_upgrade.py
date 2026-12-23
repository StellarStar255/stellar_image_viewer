"""Exercise installer handoff in clean CI machines with a disposable installation."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import updater


def spawn_helper(package, exe):
    updater.install_windows(package, hashlib.sha256(package.read_bytes()).hexdigest(),
                            exe, ["--smoke-test"])


def check_windows(package, exe):
    # Simulate a previous version in the runner's fresh test install. Inno
    # must put the executable back after the helper's parent has exited.
    expected = hashlib.sha256(exe.read_bytes()).digest()
    if not exe.is_relative_to(Path(os.environ["RUNNER_TEMP"]).resolve()):
        raise ValueError("Use a disposable install under RUNNER_TEMP")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "upgrade"
        work.mkdir()
        shutil.copy2(package, work / package.name)
        (work / "SHA256SUMS.txt").touch()
        exe.rename(Path(tmp) / "previous.exe")
        subprocess.run([sys.executable, __file__, "spawn", work / package.name, exe], check=True)
        deadline = time.monotonic() + 120
        while work.exists() and time.monotonic() < deadline:
            time.sleep(1)
        if work.exists() or hashlib.sha256(exe.read_bytes()).digest() != expected:
            raise RuntimeError("Installer handoff did not complete")
        subprocess.run([exe, "--smoke-test"], check=True, timeout=40)


def check_linux(package):
    # CI has no graphical authentication agent. Use the runner's existing
    # sudo permission to exercise the real apt and dpkg operations.
    run = updater.run
    def authorize(*args, **kwargs):
        if args[0] == "/usr/bin/pkexec":
            args = ("sudo", "-n", *args[1:])
        return run(*args, **kwargs)

    with patch.object(updater, "run", authorize):
        child = updater.install_deb(package, updater.VERSION, updater.LINUX_EXE, ["--smoke-test"])
    if child.wait(timeout=40):
        raise RuntimeError("Updated application did not launch")


if __name__ == "__main__":
    if sys.argv[1] == "spawn":
        spawn_helper(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.platform == "win32":
        check_windows(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
    else:
        check_linux(Path(sys.argv[1]).resolve())

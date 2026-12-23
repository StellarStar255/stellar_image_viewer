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
    # Surface failures in the job log instead of blocking on a modal dialog.
    helper = updater.WINDOWS_HELPER.replace(
        "[void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Stellar Image Viewer')",
        "throw",
    )
    popen = subprocess.Popen
    with (package.parent.parent / "helper.log").open("wb") as log, patch.object(
        updater, "WINDOWS_HELPER", helper
    ), patch.object(subprocess, "Popen") as launch:
        launch.side_effect = lambda *a, **kw: popen(*a, stdout=log, stderr=subprocess.STDOUT, **kw)
        updater.install_windows(package, hashlib.sha256(package.read_bytes()).hexdigest(),
                                exe, ["--smoke-test"])


def check_windows(package, exe):
    previous = hashlib.sha256(exe.read_bytes()).digest()
    if not exe.is_relative_to(Path(os.environ["RUNNER_TEMP"]).resolve()):
        raise ValueError("Use a disposable install under RUNNER_TEMP")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "upgrade"
        work.mkdir()
        shutil.copy2(package, work / package.name)
        (work / "SHA256SUMS.txt").touch()
        subprocess.run([sys.executable, __file__, "spawn", work / package.name, exe], check=True)
        deadline = time.monotonic() + 120
        while work.exists() and time.monotonic() < deadline:
            time.sleep(1)
        print((Path(tmp) / "helper.log").read_text(errors="replace"), flush=True)
        if work.exists() or hashlib.sha256(exe.read_bytes()).digest() == previous:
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

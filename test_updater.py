import hashlib
import io
import os
import plistlib
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import updater as u
from test_viewer import wait_until
from viewer import Application, QApplication, Viewer

DATA = b"sample installer"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def payload(system="mac", manifest=None):
    name = u.asset_name("2.0.0", system)
    if manifest is None:
        manifest = f"{sha(DATA)}  {name}\n".encode()
    files = {name: DATA, "SHA256SUMS.txt": manifest}
    assets = [dict(name=key, size=len(value), digest="sha256:" + sha(value),
                   browser_download_url=f"{u.RELEASES}/download/v2.0.0/{key}")
              for key, value in files.items()]
    return dict(tag_name="v2.0.0", body="新版说明", assets=assets), files


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()

    def test_versions(self):
        data, _ = payload()
        for version in ("2.0.0", "10.0.0"):
            self.assertIsNone(u.parse_release(data, version, "mac"))
        self.assertIsNotNone(u.parse_release(data, "1.99.99", "mac"))
        for flag in ["draft", "prerelease"]:
            self.assertIsNone(u.parse_release(dict(data, **{flag: True}), "1.0.0", "mac"))
        for bad in ("v2", "2.0.0", "v2.0.0-rc", "v../../tmp"):
            with self.assertRaises(ValueError):
                u.parse_release(dict(data, tag_name=bad), "1.0.0", "mac")

    def test_asset_guards(self):
        for changes in (dict(size=0), dict(size=u.MAX_SIZE+1), dict(digest=None),
                        dict(browser_download_url="https://example.invalid/x")):
            data, _ = payload()
            data["assets"][0].update(changes)
            with self.assertRaises(ValueError):
                u.parse_release(data, u.VERSION, "mac")
        data, _ = payload()
        with self.assertRaises(ValueError):
            u.parse_release(data, u.VERSION, "deb")
        data["assets"].append(data["assets"][0])
        with self.assertRaises(ValueError):
            u.parse_release(data, u.VERSION, "mac")
        with self.assertRaises(ValueError):
            u.GitHubRedirect().redirect_request(None, None, 302, "", {}, "http://github.com/file")

    def receive(self, data, files, system="mac", cancel=False):
        release = u.parse_release(data, u.VERSION, system)
        stop = Event()
        if cancel:
            stop.set()
        self.progress = []
        with patch.object(u, "fetch", side_effect=lambda url: io.BytesIO(files[url.split("/")[-1]])):
            return u.download(release, self.work, self.progress.append, stop)

    def test_three_platforms(self):
        for system in ("mac", "win", "deb"):
            path = self.receive(*payload(system), system)
            self.assertEqual(path.read_bytes(), DATA)
            self.assertEqual(self.progress[-1], 100)
            (self.work / "SHA256SUMS.txt").unlink()

    def test_corrupt_or_incomplete(self):
        for content in [DATA[:-1], DATA+b"x", b"x"*len(DATA)]:
            data, files = payload()
            name = data["assets"][0]["name"]
            files[name] = content
            with self.assertRaises(ValueError):
                self.receive(data, files)
            self.assertFalse((self.work / name).exists())
            (self.work / "SHA256SUMS.txt").unlink()

    def test_manifest_and_cancellation(self):
        for manifest in [b"invalid", b"0"*64 + b"  " + u.asset_name("2.0.0", "mac").encode()]:
            with self.assertRaises(ValueError):
                self.receive(*payload(manifest=manifest))
            self.assertFalse(self.progress)
            (self.work / "SHA256SUMS.txt").unlink()
        with self.assertRaises(InterruptedError):
            self.receive(*payload(), cancel=True)
        self.assertFalse(list(self.work.iterdir()))

    def test_install_rechecks_file(self):
        release = u.parse_release(payload()[0], u.VERSION, "mac")
        package = self.work / release.package.name
        package.write_bytes(b"x" * len(DATA))
        with patch.object(u.sys, "frozen", True, create=True), \
                patch.object(u, "target", return_value="mac"), patch.object(u, "install_mac") as mac:
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                u.install(release, package, None)
            mac.assert_not_called()
            package.write_bytes(DATA)
            u.install(release, package, self.work)
            self.assertEqual(mac.call_args.args[-1], [str(self.work)])

    def test_mac_rollback(self):
        package = self.work / "update.dmg"
        app = self.work / u.APP
        app.mkdir()
        (app / "previous").touch()

        def run(command, *args, **kwargs):
            if command == "/usr/bin/ditto":
                folder = args[1] / "Contents"
                folder.mkdir(parents=True)
                (folder / "Info.plist").write_bytes(plistlib.dumps(dict(CFBundleShortVersionString="2.0.0")))
            if command == "/usr/bin/open":
                raise RuntimeError("launch failed")

        def swap(left, right):
            temp = self.work / "backup"
            left.rename(temp)
            right.rename(left)
            temp.rename(right)

        with patch.object(u, "run", side_effect=run), patch.object(u, "swap_mac", side_effect=swap) as mocked:
            with self.assertRaisesRegex(RuntimeError, "launch failed"):
                u.install_mac(package, "2.0.0", app, [])
            self.assertEqual(mocked.call_count, 2)
            self.assertTrue((app / "previous").exists())

    def test_linux_metadata_and_relaunch(self):
        package = self.work / "test.deb"
        with patch.object(u, "run", return_value="wrong"), self.assertRaises(ValueError):
            u.install_deb(package, "2.0.0", u.LINUX_EXE, [])
        results = ["stellar-image-viewer", "amd64", "2.0.0", "", "2.0.0"]
        with patch.object(u, "run", side_effect=results) as run, patch.object(u.subprocess, "Popen") as start:
            u.install_deb(package, "2.0.0", u.LINUX_EXE, ["a b"])
            self.assertEqual(run.call_args_list[3].args[:2], ("/usr/bin/pkexec", "/usr/bin/apt-get"))
            self.assertEqual(start.call_args.args[0], [str(u.LINUX_EXE), "a b"])

    def test_windows_handoff(self):
        exe = self.work / "StellarImageViewer.exe"
        (self.work / "unins000.exe").touch()
        with patch.dict(os.environ, SystemRoot="C:/Windows"), \
                patch.object(u.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                patch.object(u.subprocess, "Popen") as start:
            path = "album & notes"
            u.install_windows(self.work / "app.exe", sha(DATA), exe, [path])
            self.assertNotIn(path, start.call_args.args[0][-1])
            self.assertEqual(start.call_args.kwargs["env"]["VIEWER_REOPEN"], path)
            self.assertEqual(start.call_args.kwargs["env"]["VIEWER_HASH"], sha(DATA))

    def test_update_dialog_and_failure(self):
        self.app = Application.instance() or Application([])
        viewer = Viewer()
        self.addCleanup(viewer.close)
        viewer.show()
        ui = viewer.updates
        data, files = payload()
        release = u.parse_release(data, u.VERSION, "mac")
        with patch.object(u, "check", return_value=release) as check, \
                patch.object(u.sys, "frozen", True, create=True), \
                patch.object(u, "download", side_effect=TimeoutError("timeout")), \
                patch.object(u, "install") as installer:
            ui.manual.trigger()
            ui.check(True)
            wait_until(lambda: ui.phase == "available")
            check.assert_called_once()
            self.assertEqual(ui.notes.toPlainText(), "新版说明")
            viewer.project.busy = True
            ui.action.click()
            self.assertEqual(ui.phase, "available")
            viewer.project.busy = False
            ui.action.click()
            wait_until(lambda: ui.phase == "error")
            self.assertIsNone(ui.work)
            installer.assert_not_called()
            check.return_value = None
            ui.action.click()
            wait_until(lambda: ui.phase == "idle")
            self.assertIn("未发现更新", ui.title.text())
            self.assertTrue(ui.notes.isHidden())
            ui.dismiss.click()

    def test_startup_and_cancel(self):
        self.app = Application.instance() or Application([])
        viewer = Viewer()
        self.addCleanup(viewer.close)
        viewer.show()
        ui = viewer.updates
        ui.auto.blockSignals(True)
        ui.auto.setChecked(False)
        release = u.parse_release(payload()[0], u.VERSION, "mac")

        def download(release, work, progress, stop):
            progress(20)
            stop.wait(3)
            raise InterruptedError()

        with patch.object(u, "check", return_value=release) as check, \
                patch.object(u.sys, "frozen", True, create=True), \
                patch.object(u, "download", side_effect=download), patch.object(u, "install") as installer:
            ui.startup()
            check.assert_not_called()
            ui.auto.setChecked(True)
            ui.startup()
            wait_until(lambda: ui.dialog.isVisible())
            ui.action.click()
            wait_until(lambda: ui.bar.value() == 20)
            folder = ui.work
            ui.dismiss.click()
            wait_until(lambda: ui.phase == "idle")
            self.assertFalse(folder.exists())
            installer.assert_not_called()

    def test_update_preserves_project(self):
        from PyQt6.QtCore import QSettings
        from PyQt6.QtGui import QImage
        self.app = Application.instance() or Application([])
        viewer = Viewer()
        self.addCleanup(viewer.close)
        viewer.show()
        project = viewer.project
        prefs = str(self.work / "settings.ini")
        project.settings = QSettings(prefs, QSettings.Format.IniFormat)
        root = self.work / "garden"
        root.mkdir()
        dest = root / "favorites"
        dest.mkdir()
        image = QImage(32, 32, QImage.Format.Format_RGB32)
        image.fill(0x338855)
        path = root / "rose.png"
        image.save(str(path))
        project.open(root)
        wait_until(lambda: viewer.path == path)
        project.mapping = {1: dest}
        ui = viewer.updates
        release = u.parse_release(payload()[0], u.VERSION, "mac")
        with patch.object(u, "check", return_value=release), \
                patch.object(u.sys, "frozen", True, create=True), \
                patch.object(u, "download", return_value=self.work / "fixture.dmg"), \
                patch.object(u, "target", return_value="mac"), \
                patch.object(u, "install") as install, patch.object(QApplication, "quit") as quit_app:
            ui.check(True)
            wait_until(lambda: ui.phase == "available")
            ui.action.click()
            wait_until(lambda: ui.phase == "done")
            quit_app.assert_called_once()
            self.assertEqual(install.call_args.args[2], root)
        next_viewer = Viewer()
        self.addCleanup(next_viewer.close)
        next_viewer.project.settings = QSettings(prefs, QSettings.Format.IniFormat)
        next_viewer.open_path(root)
        wait_until(lambda: next_viewer.path == path)
        self.assertEqual(next_viewer.project.mapping, {1: dest})

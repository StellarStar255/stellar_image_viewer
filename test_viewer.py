import tempfile
import unittest
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from PyQt6.QtCore import QMimeData, Qt, QUrl
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QTest

from viewer import Application, QApplication, Viewer


def wait_until(condition):
    deadline = monotonic() + 5
    while not condition():
        if monotonic() > deadline:
            raise AssertionError("Timed out waiting for UI")
        QTest.qWait(15)


class ViewerTest(unittest.TestCase):
    def test_paste_in_place(self):
        app = Application.instance() or Application([])
        with tempfile.TemporaryDirectory() as tmp, patch.object(QApplication, "clipboard") as clipboard:
            folder = Path(tmp)
            first, second = folder / "花 1.PNG", folder / "花 2.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0x246888)
            for path in (first, second):
                self.assertTrue(image.save(str(path)))
            (folder / "notes.txt").touch()

            def snapshot():
                return {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                        for p in folder.iterdir()}

            before = snapshot()
            mime = QMimeData()
            clipboard.return_value.mimeData.return_value = mime
            window = Viewer()
            app.window = window
            window.show()
            wait_until(window.isActiveWindow)
            for target, focus in [(second, window), (first, window.sidebar), (second, window.canvas)]:
                mime.setUrls([QUrl.fromLocalFile(str(p)) for p in
                              (folder / "notes.txt", folder / "missing.png", target, first)])
                focus.setFocus()
                QTest.keyClick(focus, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
                wait_until(lambda: window.path == target and window.model.paths == [first, second]
                           and window.info.text().startswith("64"))
            mime.clear()
            mime.setText("plain text")
            window.paste_files()
            self.assertEqual(window.path, second)
            self.assertEqual(snapshot(), before)
            window.close()

    def test_navigation(self):
        app = Application.instance() or Application([])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for i in range(1, 21):
                image = QImage(900 + i, 660, QImage.Format.Format_RGB32)
                image.fill(0x143344 * i)
                self.assertTrue(image.save(str(folder / f"风景 {i}.PNG")))
            (folder / "notes.txt").touch()
            (folder / "broken.jpg").touch()
            (folder / "sub.png").mkdir()
            window = Viewer()
            app.window = window
            window.open_path(folder / "风景 10.PNG")
            wait_until(lambda: window.model.rowCount() == 21 and
                       window.info.text().startswith("910") and
                       window.path in window.model.cache)
            self.assertEqual(window.sidebar.currentIndex().row(), 10)
            self.assertFalse(window.model.cache[window.path].pixmap(80).isNull())
            QTest.keyClick(window.sidebar, Qt.Key.Key_Right)
            wait_until(lambda: window.info.text().startswith("911"))
            window.sidebar.scrollToTop()
            QTest.qWait(30)
            QTest.mouseClick(window.sidebar.viewport(), Qt.MouseButton.LeftButton,
                             pos=window.sidebar.visualRect(window.model.index(0)).center())
            wait_until(lambda: "无法显示" in window.message.text())
            for i in range(1, 21):
                window.move_by(1)
            wait_until(lambda: window.info.text().startswith("920"))
            self.assertFalse(window.next.isEnabled())
            window.open_path(folder / "风景 2.PNG")
            single = folder / "sub.png" / "one.jpg"
            self.assertTrue(image.save(str(single)))
            window.open_path(single)
            wait_until(lambda: window.path == single and window.info.text().startswith("920"))
            QTest.qWait(100)
            self.assertEqual(window.model.paths, [single])
            window.close()


if __name__ == "__main__":
    unittest.main()

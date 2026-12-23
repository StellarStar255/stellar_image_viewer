import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtTest import QTest

from project_files import Transfer, new_folder, stamp, transfer
from test_viewer import wait_until
from viewer import Application, Viewer


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.root = base / "四季"
        self.src = self.root / "旅行" / "山谷"
        self.dst = self.root / "画册"
        self.src.mkdir(parents=True)
        self.dst.mkdir()
        for i in (10, 2, 1):
            image = QImage(260+i, 180, QImage.Format.Format_RGB32)
            image.fill(i * 0x123456)
            self.assertTrue(image.save(str(self.src / f"春 {i}.png")))
        self.first = self.src / "春 1.png"
        self.app = Application.instance() or Application([])
        self.v = Viewer()
        # Windows will not remove a fixture while a decoder still has it open.
        for pool in (self.v.scans, self.v.images, self.v.model.pool):
            self.addCleanup(pool.waitForDone)
        self.addCleanup(self.v.close)
        self.p = self.v.project
        self.p.settings = QSettings(str(base / "prefs.ini"), QSettings.Format.IniFormat)
        self.v.open_path(self.root)
        wait_until(lambda: self.v.path == self.first and self.v.isActiveWindow())

    def test_keys_undo_and_reopen(self):
        p = self.p
        p.browse(self.src)
        p.mapping[1] = self.dst
        p.grid.setFocus()
        QTest.keyClick(p.grid, Qt.Key.Key_1)
        wait_until(lambda: self.v.path == self.src / "春 2.png" and not p.busy)
        self.assertFalse(self.first.exists())
        self.assertEqual(p.items_by_path[self.dst].text(1), "1")
        self.assertEqual(p.items_by_path[self.root].text(1), "3")
        QTest.keyClick(p.grid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        wait_until(lambda: self.first.exists() and not p.busy)
        self.assertEqual(self.v.path, self.first)
        p.search.setFocus()
        QTest.keyClick(p.search, Qt.Key.Key_1)
        self.assertEqual(len(self.v.model.paths), 2)
        self.assertFalse(p.busy)
        p.search.clear()
        self.v.move_by(1)
        p.leave()
        self.v.open_path(self.root)
        wait_until(lambda: self.v.path == self.src / "春 2.png")
        self.assertEqual(p.mapping[1], self.dst)
        self.assertEqual(p.folder, self.src)
        self.v.open_path(self.first)
        wait_until(lambda: self.v.path == self.first and len(self.v.model.paths) == 3)
        self.assertFalse(p.root)

    def fast_drop(self):
        # Qt can deliver the worker result inside the native drag event loop.
        p = self.p
        completed = []
        p.ready.connect(lambda *args: completed.append(args))

        def nested_loop(action):
            p.tree.dropped.emit(self.dst)
            wait_until(lambda: bool(completed))
            return action

        with patch("project.QDrag.exec", side_effect=nested_loop):
            p.grid.startDrag(Qt.DropAction.MoveAction)
        wait_until(lambda: not p.busy)

    def test_fast_drop_last_match(self):
        p = self.p
        p.browse(self.src)
        p.search.setText("春 2")
        wait_until(lambda: bool(self.v.canvas.scene().items()))
        self.fast_drop()
        self.assertTrue((self.dst / "春 2.png").exists())
        self.assertEqual(p.items_by_path[self.src].text(1), "2")
        self.assertEqual(self.v.model.paths, [])
        self.assertFalse(self.v.canvas.scene().items())
        self.assertEqual(self.v.message.text(), "没有匹配的图片")

    def test_fast_drop_empty_and_undo(self):
        p = self.p
        p.browse(self.src)
        p.grid.selectAll()
        self.fast_drop()
        self.assertEqual(list(self.src.iterdir()), [])
        self.assertEqual(p.items_by_path[self.src].text(1), "0")
        self.assertEqual(self.v.model.rowCount(), 0)
        self.assertIsNone(self.v.path)
        self.assertFalse(self.v.canvas.scene().items())
        self.assertFalse(self.v.counter.text())
        self.assertEqual(p.selection(), [])
        p.undo()
        wait_until(lambda: not p.busy and self.v.model.rowCount() == 3)
        self.fast_drop()
        self.assertEqual(self.v.path, self.src / "春 2.png")
        self.assertEqual(self.v.model.rowCount(), 2)

    def test_batch(self):
        p = self.p
        p.browse(self.src)
        p.grid.selectAll()
        p.send(self.dst)
        wait_until(lambda: not p.busy)
        self.assertEqual(list(self.src.iterdir()), [])
        self.assertIsNone(self.v.path)
        p.undo()
        wait_until(lambda: not p.busy and len(self.v.model.paths) == 3)
        p.grid.selectAll()
        p.send(self.dst, True)
        wait_until(lambda: not p.busy and len(p.folders[self.dst]) == 3)
        for file in self.src.iterdir():
            self.assertEqual(file.read_bytes(), (self.dst / file.name).read_bytes())
        (self.dst / self.first.name).unlink()
        wait_until(lambda: len(p.folders[self.dst]) == 2)

    def test_grid_and_tree(self):
        p = self.p
        p.tree.expandAll()
        QTest.qWait(40)
        point = p.tree.visualItemRect(p.items_by_path[self.src]).center()
        QTest.mouseClick(p.tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(p.folder, self.src)
        p.slider.setValue(90)
        QTest.qWait(40)
        for row, modifier in [(0, Qt.KeyboardModifier.NoModifier),
                              (1, Qt.KeyboardModifier.ControlModifier)]:
            pos = p.grid.visualRect(self.v.model.index(row)).center()
            QTest.mouseClick(p.grid.viewport(), Qt.MouseButton.LeftButton, modifier, pos)
        self.assertEqual(len(p.grid.selectedIndexes()), 2)
        p.tree.dropped.emit(self.dst)
        wait_until(lambda: not p.busy)
        self.assertEqual(len(list(self.dst.iterdir())), 2)
        self.assertEqual(self.v.path.name, "春 10.png")
        p.undo()
        wait_until(lambda: not p.busy)
        p.navigate(-1)
        self.assertEqual(p.folder, self.root)
        p.navigate(1)
        self.assertEqual(p.folder, self.src)
        folder = new_folder(self.root, self.dst, "印刷")
        wait_until(lambda: folder in p.folders)
        p.browse(folder)
        self.assertIsNone(self.v.path)
        self.assertFalse(p.grid.selectedIndexes())

    def test_mixed_batch(self):
        p = self.p
        p.browse(self.src)
        taken = self.dst / self.first.name
        taken.write_bytes(b"keep")
        p.grid.selectAll()
        p.send(self.dst)
        wait_until(lambda: not p.busy)
        self.assertEqual(taken.read_bytes(), b"keep")
        self.assertEqual(list(self.src.iterdir()), [self.first], self.v.statusBar().currentMessage())
        self.assertEqual(len(p.history[-1][0]), 2)
        p.undo()
        wait_until(lambda: not p.busy)
        self.assertEqual(len(list(self.src.iterdir())), 3)
        self.assertEqual(list(self.dst.iterdir()), [taken])

    def test_direct_images(self):
        p = self.p
        parent = self.src.parent
        self.assertFalse(p.direct_items)
        direct = parent / "风景.png"
        direct.write_bytes(self.first.read_bytes())
        p.refresh()
        wait_until(lambda: parent in p.direct_items)
        item = p.items_by_path[parent]
        self.assertEqual(item.text(1), "4")
        node = item.child(0)
        self.assertEqual(node.text(0), "当前目录图片")
        self.assertEqual(node.text(1), "1")
        self.assertFalse(node.icon(0).pixmap(16).isNull())
        p.browse(parent)
        self.assertEqual(len(self.v.model.paths), 4)
        item.setExpanded(True)
        QTest.qWait(40)
        QTest.mouseClick(p.tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=p.tree.visualItemRect(node).center())
        self.assertEqual(self.v.model.paths, [direct])
        with patch("project.QFile.moveToTrash") as mover:
            p.tree.setFocus()
            QTest.keyClick(p.tree, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
            mover.assert_not_called()
        p.search.setText("春")
        self.assertFalse(self.v.model.paths)
        p.search.clear()
        p.navigate(-1)
        self.assertEqual(len(self.v.model.paths), 4)
        p.navigate(1)
        self.assertEqual(self.v.model.paths, [direct])
        p.leave()
        self.v.open_path(self.root)
        wait_until(lambda: self.v.path == direct)
        self.assertEqual(self.v.model.paths, [direct])
        p.send(self.dst)
        wait_until(lambda: not p.busy)
        self.assertNotIn(parent, p.direct_items)
        self.assertEqual(p.tree.currentItem(), p.items_by_path[parent])
        self.assertEqual(len(self.v.model.paths), 3)
        p.search.setText("春")
        p.undo()
        wait_until(lambda: not p.busy)
        self.assertFalse(p.search.text())
        self.assertEqual(self.v.model.paths, [direct])
        self.assertEqual(p.tree.currentItem(), p.direct_items[parent])
        p.browse(self.src)
        p.tree.dropped.emit(p.direct_items[parent].folder)
        wait_until(lambda: not p.busy)
        self.assertTrue((parent / self.first.name).is_file())
        self.assertEqual(p.direct_items[parent].text(1), "2")
        self.assertEqual(p.items_by_path[parent].text(1), "4")
        self.assertFalse((parent / "当前目录图片").exists())

    def test_folder_multiselect(self):
        p = self.p
        folders = [self.root / f"展区{i}" for i in range(4)]
        for path in folders:
            path.mkdir()
            (path / "画.png").write_bytes(self.first.read_bytes())
        p.refresh()
        wait_until(lambda: folders[-1] in p.folders)
        p.tree.expandAll()
        QTest.qWait(60)

        def click(folder, modifier=Qt.KeyboardModifier.NoModifier, button=Qt.MouseButton.LeftButton):
            pos = p.tree.visualItemRect(p.items_by_path[folder]).center()
            QTest.mouseClick(p.tree.viewport(), button, modifier, pos)

        click(folders[0])
        click(folders[-1], Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(len(p.tree.selectedItems()), 4)
        self.assertEqual(len(self.v.model.paths), 4)
        click(folders[1], Qt.KeyboardModifier.ControlModifier)
        chosen = {folders[0], folders[2], folders[3]}
        self.assertEqual({i.folder for i in p.tree.selectedItems()}, chosen)
        self.assertEqual({path.parent for path in self.v.model.paths}, chosen)
        with patch("project.QMenu.exec"):
            click(folders[2], button=Qt.MouseButton.RightButton)
        self.assertEqual({i.folder for i in p.tree.selectedItems()}, chosen)

        def move(path):
            target = self.root.parent / Path(path).name
            Path(path).rename(target)
            return True, str(target)

        with patch("project.QFile.moveToTrash", side_effect=move):
            QTest.keyClick(p.tree, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
        wait_until(lambda: not chosen.intersection(p.folders))
        self.assertTrue(folders[1].exists())
        self.assertEqual(len(p.history), 1)
        folders[0].mkdir()
        p.undo()
        wait_until(lambda: folders[2] in p.folders)
        self.assertTrue((folders[3] / "画.png").exists())
        self.assertFalse((folders[0] / "画.png").exists())
        self.assertEqual(len(p.history[-1].entries), 1)
        folders[0].rename(self.root / "临时")
        p.undo()
        wait_until(lambda: len(p.folders.get(folders[0], [])) == 1)
        self.assertFalse(p.history)

    def test_parent_selection(self):
        p = self.p
        p.tree.expandAll()
        QTest.qWait(40)
        for folder, modifier in [(self.src.parent, Qt.KeyboardModifier.NoModifier),
                                 (self.src, Qt.KeyboardModifier.ShiftModifier)]:
            pos = p.tree.visualItemRect(p.items_by_path[folder]).center()
            QTest.mouseClick(p.tree.viewport(), Qt.MouseButton.LeftButton, modifier, pos)
        self.assertEqual(len(p.tree.selectedItems()), 2)
        self.assertEqual(len(self.v.model.paths), 3)
        self.assertEqual(list(p.trash_targets(p.tree.selectedItems())), [self.src.parent])

    def test_trash_folder(self):
        p = self.p
        parent = self.src.parent
        p.browse(self.src)
        p.mapping = {1: self.src, 2: self.dst}
        (parent / "notes.txt").write_text("demo")
        trash = self.root.parent / "bin"

        def move(path):
            Path(path).rename(trash)
            return True, str(trash)

        with patch("project.QFile.moveToTrash", side_effect=move) as mover:
            p.tree.setFocus()
            p.tree.setCurrentItem(p.items_by_path[self.root])
            QTest.keyClick(p.tree, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
            mover.assert_not_called()
            p.tree.clearSelection()
            p.tree.setCurrentItem(p.items_by_path[parent])
            self.assertEqual([node.folder for node in p.tree.selectedItems()], [parent])
            self.v.images.waitForDone()
            self.v.model.pool.waitForDone()
            QTest.keyClick(p.tree, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
            mover.assert_called_once_with(str(parent))
            self.assertFalse(parent.exists(), self.v.statusBar().currentMessage())
        wait_until(lambda: parent not in p.folders)
        self.assertEqual(p.folder, self.root)
        self.assertEqual(p.mapping, {2: self.dst})
        self.assertFalse(self.v.model.paths)
        self.assertIsNone(self.v.path)
        self.assertEqual(p.items_by_path[self.root].text(1), "0")
        self.assertEqual((trash / "notes.txt").read_text(), "demo")
        self.assertTrue((trash / self.first.relative_to(parent)).exists())

        self.assertEqual(p.undo_btn.text(), "撤销删除")
        QTest.keyClick(p.tree, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        wait_until(lambda: self.first.exists() and self.v.path == self.first)
        self.assertEqual((parent / "notes.txt").read_text(), "demo")
        self.assertEqual(p.mapping[1], self.src)
        self.assertFalse(p.history)

    def test_trash_failure_and_replacement(self):
        p = self.p
        with patch("project.QFile.moveToTrash", return_value=(False, "")) as move:
            p.trash_folder(self.dst)
            self.assertTrue(self.dst.exists())
            before = self.dst.stat()
            self.dst.rename(self.root / "backup")
            self.dst.mkdir()
            p.trash_folder(self.dst, before)
            move.assert_called_once()
            self.assertTrue(self.dst.exists())
            self.assertFalse(p.history)

    def test_trash_shortcut_scope_and_conflict(self):
        p = self.p
        trash = self.root.parent / "bin"
        p.browse(self.src)
        p.send(self.dst)
        wait_until(lambda: not p.busy)
        def move(path):
            Path(path).rename(trash)
            return True, str(trash)
        with patch("project.QFile.moveToTrash", side_effect=move) as mover:
            p.search.setFocus()
            QTest.keyClick(p.search, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
            p.grid.setFocus()
            QTest.keyClick(p.grid, Qt.Key.Key_Backspace, Qt.KeyboardModifier.ControlModifier)
            mover.assert_not_called()
            p.trash_folder(self.dst)
        wait_until(lambda: self.dst not in p.folders)
        self.dst.mkdir()
        p.undo_btn.click()
        self.assertTrue((trash / self.first.name).exists())
        self.assertEqual(len(p.history), 2)
        self.dst.rename(self.root / "new")
        p.undo_btn.click()
        wait_until(lambda: self.dst in p.folders)
        self.assertEqual(p.undo_btn.text(), "撤销移动")
        p.undo_btn.click()
        wait_until(lambda: self.first.exists() and not p.busy)

    def test_conflicts(self):
        dst = self.dst / self.first.name
        req = Transfer(self.first, dst, stamp(self.first))
        dst.write_bytes(b"existing")
        for copy in [True, False]:
            self.assertFalse(transfer(self.root, [req], copy)[0])
            self.assertEqual(dst.read_bytes(), b"existing")
            self.assertTrue(self.first.exists())
        dst.unlink()
        self.assertEqual(transfer(self.root, [req])[0], [req])
        self.first.write_bytes(b"new")
        self.assertFalse(transfer(self.root, [req.reverse()])[0])
        self.assertEqual(self.first.read_bytes(), b"new")
        self.first.unlink()
        dst.write_bytes(b"changed")
        self.assertFalse(transfer(self.root, [req.reverse()])[0])
        self.assertFalse(self.first.exists())
        with self.assertRaises(ValueError):
            new_folder(self.root, self.src, "../escape")
        link = self.root / "link"
        link.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            new_folder(self.root, link, "external")

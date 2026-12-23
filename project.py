import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from PyQt6.QtCore import (QFile, QFileSystemWatcher, QMimeData, QObject, QSettings, QSignalBlocker, QSize,
                          Qt, QTimer, QUrl, pyqtSignal)
from PyQt6.QtGui import QColor, QDesktopServices, QDrag, QIcon, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListView, QMenu, QMessageBox, QPushButton,
    QSlider, QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QWidget, QVBoxLayout,
)

from project_files import Transfer, check_folder, move_exclusive, new_folder, scan, transfer


@dataclass
class TrashedFolder:
    original: Path
    trashed: Path
    identity: os.stat_result
    parent_identity: os.stat_result
    shortcuts: dict


@dataclass
class TrashBatch:
    entries: list[TrashedFolder]
    folder: Path
    direct: bool
    picture: Path | None


class Tile(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect.adjusted(3, 3, -3, -3)
        selected = option.state & QStyle.StateFlag.State_Selected
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#285996" if selected else "#292e38"))
        painter.drawRoundedRect(rect, 6, 6)
        area = rect.adjusted(5, 5, -5, -26)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        icon.paint(painter, area, Qt.AlignmentFlag.AlignCenter)
        painter.setPen(QColor("#edf0f6"))
        text = option.fontMetrics.elidedText(index.data(), Qt.TextElideMode.ElideMiddle, rect.width()-10)
        painter.drawText(rect.adjusted(4, rect.height()-25, -4, 0), Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()


class Grid(QListView):
    dragging = False
    dragEnded = pyqtSignal()

    def startDrag(self, actions):
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("application/x-viewer-grid", b"selection")
        drag.setMimeData(mime)
        drag.setPixmap(self.currentIndex().data(Qt.ItemDataRole.DecorationRole).pixmap(90))
        self.dragging = True
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.dragging = False
            self.dragEnded.emit()


def photo_icon():
    pixmap = QPixmap()
    pixmap.loadFromData(b"""<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 24 24">
        <rect x="1" y="3" width="22" height="18" rx="4" fill="#65d8ed"/>
        <circle cx="16" cy="8" r="2" fill="#133850"/>
        <path d="M3 17L9 9L14 15L17 12L21 17V19H3Z" fill="#133850"/>
    </svg>""", "SVG")
    return QIcon(pixmap)


class Tree(QTreeWidget):
    dropped = pyqtSignal(object)

    def dragEnterEvent(self, event):
        if event.source() is self.grid:
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item and event.source() is self.grid:
            self.setDropIndicatorShown(False)
            self.setCurrentItem(item)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item and event.source() is self.grid:
            event.acceptProposedAction()
            self.dropped.emit(item.folder)


def strip():
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(12, 6, 12, 6)
    layout.setSpacing(6)
    widget.hide()
    return widget, layout


def button(layout, label, callback):
    btn = QPushButton(label)
    btn.clicked.connect(lambda: callback())
    layout.addWidget(btn)
    return btn


class Project(QObject):
    ready = pyqtSignal(int, object, object)

    def __init__(self, viewer, split, layout, job, formats, sort_key):
        super().__init__(viewer)
        self.v, self.split, self.job = viewer, split, job
        self.formats, self.sort_key = formats, sort_key
        self.normal = viewer.sidebar
        self.settings = QSettings("Stellar", "ImageViewer")
        self.root = self.folder = None
        self.folders = {}
        self.history = []
        self.mapping = {}
        self.serial = 0
        self.busy = False
        self.pending_transfer = None
        self.cancel = Event()
        self.ready.connect(self.complete)
        self.watcher = QFileSystemWatcher(self)
        self.timer = QTimer(self, singleShot=True, interval=500)
        self.timer.timeout.connect(self.refresh)
        self.watcher.directoryChanged.connect(lambda: self.timer.start())

        self.direct = False
        self.direct_items = {}
        self.photo_icon = photo_icon()
        self.tree = Tree()
        self.tree.setSelectionMode(Tree.SelectionMode.ExtendedSelection)
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["项目目录", "图片"])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.setColumnWidth(1, 55)
        self.tree.setAcceptDrops(True)
        self.tree.setAutoExpandDelay(600)
        self.tree.setDragDropMode(Tree.DragDropMode.DropOnly)
        self.tree.itemClicked.connect(self.tree_clicked)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.folder_menu)
        self.tree.dropped.connect(self.send)
        self.delete_key = QShortcut("Ctrl+Backspace", self.tree)
        self.delete_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.delete_key.setAutoRepeat(False)
        self.delete_key.activated.connect(self.trash_selected_folder)
        self.tree.setStyleSheet("QTreeWidget{border:0} QTreeWidget::item{height:29px} QTreeWidget::item:selected{background:#285996}")
        self.grid = self.tree.grid = Grid()
        self.grid.dragEnded.connect(self.drag_ended)
        self.grid.setItemDelegate(Tile(self.grid))
        self.grid.setViewMode(Grid.ViewMode.IconMode)
        self.grid.setMovement(Grid.Movement.Static)
        self.grid.setResizeMode(Grid.ResizeMode.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setVerticalScrollMode(Grid.ScrollMode.ScrollPerPixel)
        self.grid.setSelectionMode(Grid.SelectionMode.ExtendedSelection)
        self.grid.setDragEnabled(True)
        self.grid.setModel(viewer.model)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.grid_menu)
        self.grid.selectionModel().currentChanged.connect(
            lambda index, _: viewer.selected(index) if self.root else None)
        self.grid.selectionModel().selectionChanged.connect(self.update_count)
        split.insertWidget(0, self.tree)
        split.insertWidget(1, self.grid)
        self.tree.hide()
        self.grid.hide()

        self.top, row = strip()
        layout.insertWidget(1, self.top)
        button(row, "退出项目", self.leave)
        button(row, "‹", lambda: self.navigate(-1))
        button(row, "›", lambda: self.navigate(1))
        button(row, "刷新", self.refresh)
        button(row, "＋ 文件夹", lambda: self.create(self.folder))
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索当前目录及子目录的图片")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda: self.render(self.v.path))
        self.search.returnPressed.connect(self.grid.setFocus)
        row.addWidget(self.search, 1)
        row.addWidget(QLabel("缩略图"))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(84, 210)
        self.slider.setFixedWidth(100)
        self.slider.valueChanged.connect(self.resize_grid)
        self.slider.setValue(int(self.settings.value("size", 130)))
        row.addWidget(self.slider)
        self.location = QLabel()
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setMinimumWidth(0)
        self.location.setSizePolicy(self.location.sizePolicy().Policy.Ignored,
                                    self.location.sizePolicy().Policy.Preferred)
        self.v.statusBar().addPermanentWidget(self.location, 1)
        self.v.statusBar().hide()
        self.count = QLabel()
        row.addWidget(self.count)
        button(row, "移动到…", lambda: self.pick(False))
        button(row, "复制到…", lambda: self.pick(True))

        self.bottom, row = strip()
        layout.addWidget(self.bottom)
        row.addWidget(QLabel("快速移动"))
        self.keys = {}
        self.shortcuts = []
        for n in range(1, 5):
            self.keys[n] = button(row, str(n), lambda i=n: self.quick(i))
            shortcut = QShortcut(str(n), viewer)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(lambda i=n: self.quick(i))
            self.shortcuts.append(shortcut)
        row.addStretch()
        button(row, "设置快捷键", self.configure)
        self.undo_btn = button(row, "撤销移动", self.undo)
        undo = QShortcut("Ctrl+Z", viewer)
        undo.activated.connect(self.undo)
        undo.setAutoRepeat(False)
        self.shortcuts.append(undo)
        QApplication.instance().focusChanged.connect(self.focus)
        self.focus()
        self.update_keys()

    def drag_ended(self):
        if self.pending_transfer is not None:
            result, self.pending_transfer = self.pending_transfer, None
            self.finish_transfer(result)
        if self.folder in self.folders:
            self.tree.setCurrentItem(self.active_item())

    def focus(self, *_):
        for shortcut in self.shortcuts:
            shortcut.setEnabled(bool(self.root) and not self.search.hasFocus())

    def resize_grid(self, size):
        self.grid.setIconSize(QSize(size, int(size * .8)))
        self.grid.setGridSize(QSize(size + 16, int(size * .8) + 42))
        self.grid.doItemsLayout()

    def choose(self):
        if self.busy:
            return
        box = QDialog(self.v)
        box.setWindowTitle("打开项目")
        layout = QVBoxLayout(box)
        layout.addWidget(QLabel("输入项目根目录，或选择最近打开的项目"))
        row = QHBoxLayout()
        layout.addLayout(row)
        path = QComboBox()
        path.setEditable(True)
        path.setMinimumWidth(420)
        path.addItems(self.settings.value("recent", [], type=list))
        row.addWidget(path)

        def browse():
            name = QFileDialog.getExistingDirectory(box, "选择项目目录", path.currentText())
            if name:
                path.setEditText(name)

        button(row, "浏览…", browse)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(box.accept)
        buttons.rejected.connect(box.reject)
        layout.addWidget(buttons)
        if box.exec() and path.currentText():
            self.open(Path(path.currentText()).expanduser())

    def save(self):
        if self.root:
            data = dict(folder=str(self.folder), direct=self.direct, path=str(self.v.path or ""),
                        keys={k: str(p) for k, p in self.mapping.items()})
            self.settings.setValue("projects/" + str(self.root), json.dumps(data))
            self.settings.setValue("size", self.slider.value())

    def open(self, root):
        if self.busy:
            return
        root = root.resolve()
        if not root.is_dir():
            QMessageBox.warning(self.v, "无法打开项目", str(root))
            return
        self.save()
        if not self.root:
            self.sizes = self.split.sizes()
            self.hidden = self.normal.isHidden()
            self.previous = self.v.path
        self.timer.stop()
        self.unwatch()
        self.root = root
        self.v.folder_id += 1
        self.folders = {}
        self.history.clear()
        self.search.clear()
        data = json.loads(self.settings.value("projects/" + str(root), "{}"))
        self.mapping = {int(k): Path(v) for k, v in data.get("keys", {}).items()}
        self.folder = Path(data.get("folder", str(root)))
        self.direct = data.get("direct", False)
        self.trail, self.pos = [(self.folder, self.direct)], 0
        self.v.sidebar = self.grid
        self.v.statusBar().show()
        self.normal.hide()
        for widget in (self.top, self.bottom, self.grid, self.tree):
            widget.show()
        self.split.setSizes([235, 330, 0, 600])
        self.focus()
        self.update_keys()
        self.tree.clear()
        self.direct_items.clear()
        self.items_by_path = {}
        self.clear("正在读取项目…")
        self.refresh(Path(data.get("path", "")))

    def leave(self, restore=True):
        if self.busy or not self.root:
            return
        self.save()
        self.cancel.set()
        self.serial += 1
        self.timer.stop()
        self.unwatch()
        self.root = None
        self.folders.clear()
        self.tree.clear()
        self.direct_items.clear()
        self.items_by_path = {}
        self.stamps = {}
        self.history.clear()
        self.v.sidebar = self.normal
        for widget in (self.top, self.bottom, self.grid, self.tree):
            widget.hide()
        self.normal.setVisible(not self.hidden)
        self.split.setSizes(self.sizes)
        self.focus()
        self.v.statusBar().clearMessage()
        self.v.statusBar().hide()
        self.clear(self.v.welcome)
        if restore and self.previous and self.previous.is_file():
            self.v.open_path(self.previous)

    def clear(self, message):
        v = self.v
        self.location.clear()
        v.image_id += 1
        v.path = None
        v.model.replace([])
        v.canvas.scene().clear()
        v.message.setText(message)
        v.stack.setCurrentWidget(v.message)
        v.prev.setEnabled(False)
        v.next.setEnabled(False)
        for label in (v.info, v.percent, v.counter):
            label.clear()
        v.setWindowTitle(f"{self.root} — Stellar Image Viewer" if self.root else "Stellar Image Viewer")

    def start(self, func, *args):
        self.serial += 1
        self.cancel.set()
        self.cancel = Event()
        self.v.scans.clear()
        if func is scan:
            args += (self.cancel,)
        self.v.scans.start(self.job(self, self.serial, func, self.root, *args))

    def unwatch(self):
        if self.watcher.directories():
            self.watcher.removePaths(self.watcher.directories())

    def refresh(self, preferred=None):
        if self.root and not self.busy:
            self.preferred = preferred
            self.start(scan, self.formats, self.sort_key)

    def complete(self, serial, root, result):
        if serial != self.serial or not self.root or result is None:
            return
        if self.grid.dragging:
            # QDrag.exec runs a nested event loop. Keep the index and views
            # together until the grid can safely reset its selection.
            if self.busy:
                self.pending_transfer = result
            else:
                self.timer.start()
            return
        if self.busy:
            self.finish_transfer(result)
            return
        if isinstance(result, str):
            self.folders.clear()
            self.tree.clear()
            self.direct_items.clear()
            self.clear("无法读取项目\n" + result)
            return
        folders, stamps, errors = result
        if (self.preferred is None and folders == self.folders and stamps == self.stamps
                and not errors):
            return
        if self.folder not in folders:
            self.trail, self.pos = [(root, False)], 0
        self.v.model.cache.clear()
        self.folders, self.stamps = folders, stamps
        recent = self.settings.value("recent", [], type=list)
        self.settings.setValue("recent", [str(root)] + [x for x in recent if x != str(root)][:9])
        self.unwatch()
        failed = self.watcher.addPaths([str(p) for p in self.folders])
        if failed:
            errors.append("部分目录无法监听，请手动刷新")
        self.rebuild()
        self.render(self.preferred or self.v.path)
        if errors:
            self.notice(errors[0])

    def rebuild(self):
        root = self.root
        selection = [(node.folder, node.direct) for node in self.tree.selectedItems()]
        expanded = {p for p, item in getattr(self, "items_by_path", {}).items()
                    if self.tree.topLevelItemCount() and item.isExpanded()}
        self.tree.clear()
        self.direct_items.clear()
        self.items_by_path = {}
        counts = {p: len(files) for p, files in self.folders.items()}
        parents = {p.parent for p in self.folders if p != root}
        for p in reversed(self.folders):
            if p != root:
                counts[p.parent] += counts[p]
        for p in self.folders:
            parent = self.items_by_path.get(p.parent, self.tree)
            item = QTreeWidgetItem(parent, [p.name or str(p), str(counts[p])])
            item.folder = p
            item.direct = False
            if p in parents and self.folders[p]:
                node = QTreeWidgetItem(item, ["当前目录图片", str(len(self.folders[p]))])
                node.folder = p
                node.direct = True
                node.setIcon(0, self.photo_icon)
                node.setForeground(0, QColor("#82deef"))
                node.setToolTip(0, f"仅显示此目录内的图片，不含子目录。拖到这里可移入 {p}")
                self.direct_items[p] = node
            item.setToolTip(0, str(p))
            self.items_by_path[p] = item
            item.setExpanded(p == root or p in expanded)
        if self.folder not in self.folders:
            self.folder = root
        if self.folder not in self.direct_items:
            self.direct = False
        if len(selection) > 1 and (self.folder, self.direct) in selection:
            self.tree.setCurrentItem(self.active_item())
            for path, direct in selection:
                node = (self.direct_items if direct else self.items_by_path).get(path)
                if node:
                    node.setSelected(True)

    def active_item(self):
        return (self.direct_items if self.direct else self.items_by_path)[self.folder]

    def notice(self, text):
        self.v.statusBar().show()
        self.v.statusBar().showMessage(text, 7000)

    def tree_clicked(self, item, column):
        selected = self.tree.selectedItems()
        if not selected:
            self.clear("请选择文件夹")
            self.update_count()
            return
        if not item.isSelected():
            item = selected[0]
        self.browse(item.folder, direct=item.direct, keep_selection=True)

    def browse(self, folder, record=True, direct=False, keep_selection=False):
        if self.busy or folder not in self.folders:
            return
        direct = direct and folder in self.direct_items
        if record and (self.folder, self.direct) != (folder, direct):
            self.trail[self.pos+1:] = [(folder, direct)]
            self.pos += 1
        self.folder, self.direct = folder, direct
        if not keep_selection:
            self.tree.clearSelection()
        self.render()

    def navigate(self, step):
        pos = self.pos + step
        if not self.busy and 0 <= pos < len(self.trail):
            self.pos = pos
            folder, direct = self.trail[pos]
            self.browse(folder, record=False, direct=direct)

    def render(self, preferred=None):
        if self.folder not in self.folders or self.busy or self.grid.dragging:
            return
        item = self.active_item()
        if not item.isSelected():
            self.tree.setCurrentItem(item)
            item.setSelected(True)
        self.tree.scrollToItem(item)
        query = self.search.text().casefold()
        selected = self.tree.selectedItems()
        recursive = {node.folder for node in selected if not node.direct}
        direct = {node.folder for node in selected if node.direct}
        groups = (files for d, files in self.folders.items()
                  if d in direct or d in recursive or not recursive.isdisjoint(d.parents))
        paths = [p for files in groups for p in files if not query or query in p.name.casefold()]
        if not paths:
            self.clear("没有匹配的图片" if query else "此目录暂无图片")
            self.update_count()
            return
        self.v.path = None
        self.v.model.replace(paths, retain=True)
        index = self.v.model.index(paths.index(preferred) if preferred in paths else 0)
        self.grid.setCurrentIndex(index)
        self.grid.scrollTo(index)
        self.update_count()

    def update_count(self):
        count = len(self.tree.selectedItems())
        prefix = f"{count} 个目录 · " if count > 1 else ""
        self.count.setText(f"{prefix}选中 {len(self.grid.selectedIndexes())} / {len(self.v.model.paths)}")

    def update_keys(self):
        for n, btn in self.keys.items():
            folder = self.mapping.get(n)
            btn.setText(f"{n}  {folder.name[:10] if folder else '设置…'}")
            btn.setToolTip(str(folder or "设置快速移动目录"))
        deleted = self.history and isinstance(self.history[-1], TrashBatch)
        self.undo_btn.setText("撤销删除" if deleted else "撤销移动")
        self.undo_btn.setEnabled(bool(self.history))

    def configure(self):
        if self.busy or not self.folders:
            return
        dialog = QDialog(self.v)
        dialog.setWindowTitle("设置快速移动目录")
        layout = QVBoxLayout(dialog)
        boxes = {}
        for n in self.keys:
            layout.addWidget(QLabel(f"数字键 {n}"))
            box = boxes[n] = QComboBox()
            box.setMinimumWidth(350)
            box.addItem("未设置", None)
            for folder in self.folders:
                box.addItem(str(folder.relative_to(self.root)) if folder != self.root else "项目根目录", folder)
                if self.mapping.get(n) == folder:
                    box.setCurrentIndex(box.count()-1)
            layout.addWidget(box)
        button(layout, "保存", dialog.accept)
        if dialog.exec():
            self.mapping = {n: box.currentData() for n, box in boxes.items() if box.currentData()}
            self.update_keys()
            self.save()

    def quick(self, n):
        if self.grid.dragging or self.busy:
            return
        if self.mapping.get(n) in self.folders:
            self.send(self.mapping[n])
        else:
            self.configure()

    def create(self, parent):
        if self.busy or parent not in self.folders:
            return
        name, ok = QInputDialog.getText(self.v, "新建文件夹", f"在 {parent.name} 下创建")
        if ok:
            try:
                new_folder(self.root, parent, name)
                self.items_by_path[parent].setExpanded(True)
                self.refresh()
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self.v, "创建失败", str(exc))

    def trash_targets(self, items):
        # A selected parent already includes its descendants.
        paths = {item.folder for item in items if not item.direct and item.folder != self.root}
        targets = {}
        for folder in sorted(paths):
            if not paths.isdisjoint(folder.parents):
                continue
            try:
                targets[folder] = folder.lstat()
            except OSError:
                continue
        return targets

    def trash_selected_folder(self):
        current = self.tree.currentItem()
        if (not self.tree.hasFocus() or self.grid.dragging or not current
                or current.folder == self.root or current.direct):
            return
        self.trash_folders(self.trash_targets(self.tree.selectedItems()))

    def trash_folder(self, folder, expected=None):
        self.trash_folders({folder: expected})

    def trash_folders(self, targets):
        root = self.root
        if self.busy or not root or not targets or self.grid.dragging:
            return
        batch = TrashBatch([], self.folder, self.direct, self.v.path)
        deleted, failures = set(), []
        for folder, expected in targets.items():
            if folder == root or folder not in self.folders:
                continue
            try:
                check_folder(root, folder)
                before = folder.stat()
                if expected and not os.path.samestat(before, expected):
                    raise ValueError("文件夹已被替换，请刷新后重试")
                parent = folder.parent.stat()
                # Windows directory watches can hold descendants open during rename.
                watches = [p for p in self.watcher.directories()
                           if sys.platform == "win32" and Path(p).is_relative_to(folder)]
                if watches:
                    self.watcher.removePaths(watches)
                try:
                    ok, destination = QFile.moveToTrash(str(folder))
                finally:
                    if watches and folder.exists():
                        self.watcher.addPaths(watches)
                if not ok:
                    raise OSError("系统无法移到废纸篓")
            except (OSError, ValueError, RuntimeError) as exc:
                failures.append(f"{folder.name}：{exc}")
                continue
            deleted.add(folder)
            removed = {k: p for k, p in self.mapping.items() if p.is_relative_to(folder)}
            for key in removed:
                del self.mapping[key]
            if destination:
                batch.entries.append(TrashedFolder(folder, Path(destination), before, parent, removed))
        if batch.entries:
            self.history.append(batch)
        if deleted:
            self.update_keys()
            def removed_path(path):
                return path in deleted or not deleted.isdisjoint(path.parents)

            while removed_path(self.folder):
                self.folder, self.direct = self.folder.parent, False
            past = [entry for entry in self.trail[:self.pos] if not removed_path(entry[0])]
            future = [entry for entry in self.trail[self.pos+1:] if not removed_path(entry[0])]
            self.pos = len(past)
            self.trail = past + [(self.folder, self.direct)] + future
            self.tree.clearSelection()
            self.grid.setFocus()
        self.refresh()
        message = f"已将 {len(deleted)} 个文件夹移到废纸篓"
        if failures:
            message += f" · {len(failures)} 个失败 · {failures[0]}"
        elif len(batch.entries) < len(deleted):
            message += " · 部分目录需从系统废纸篓还原"
        elif batch.entries:
            message += " · 可撤销删除"
        self.notice(message)

    def restore_batch(self, batch):
        pending, errors = [], []
        for entry in batch.entries:
            folder = entry.original
            try:
                check_folder(self.root, folder.parent)
                if not os.path.samestat(entry.parent_identity, folder.parent.stat()):
                    raise ValueError("原父目录已被替换")
                if not os.path.samestat(entry.identity, entry.trashed.lstat()):
                    raise ValueError("废纸篓中的文件夹已改变")
                move_exclusive(entry.trashed, folder)
            except (OSError, ValueError, RuntimeError) as exc:
                pending.append(entry)
                reason = "原位置已占用，未覆盖" if isinstance(exc, FileExistsError) else str(exc)
                errors.append(f"{folder.name}：{reason}")
                continue
            for key, path in entry.shortcuts.items():
                self.mapping.setdefault(key, path)

        restored = len(batch.entries) - len(pending)
        batch.entries = pending
        if not pending:
            self.history.pop()
        self.update_keys()
        if restored:
            if batch.folder.is_dir():
                self.folder, self.direct = batch.folder, batch.direct
                self.trail[self.pos] = (self.folder, self.direct)
            self.refresh(batch.picture or self.folder)
        message = f"已恢复 {restored} 个文件夹"
        if errors:
            message += f" · {len(errors)} 个未恢复，可重试 · {errors[0]}"
        self.notice(message)

    def folder_menu(self, point):
        item = self.tree.itemAt(point)
        if not item:
            return
        folder = item.folder
        menu = QMenu(self.v)
        items = self.tree.selectedItems() if item.isSelected() else [item]
        if len(items) == 1:
            menu.addAction("移动所选图片到这里", lambda: self.send(folder))
            menu.addAction("复制所选图片到这里", lambda: self.send(folder, True))
            menu.addAction("新建文件夹", lambda: self.create(folder))
            menu.addAction("在 Finder 中打开", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
            menu.addSeparator()
        targets = self.trash_targets(items)
        label = f"删除 {len(targets)} 个文件夹" if len(items) > 1 else "删除文件夹"
        label += "（移到废纸篓）\t" + self.delete_key.key().toString(QKeySequence.SequenceFormat.NativeText)
        trash = menu.addAction(label, lambda: self.trash_folders(targets))
        trash.setEnabled(bool(targets) and folder != self.root and not item.direct and not self.busy)
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def grid_menu(self, point):
        index = self.grid.indexAt(point)
        if not index.isValid():
            return
        if not self.grid.selectionModel().isSelected(index):
            self.grid.setCurrentIndex(index)
        path = self.v.model.paths[index.row()]
        menu = QMenu(self.v)
        menu.addAction("移动到…", lambda: self.pick(False))
        menu.addAction("复制到…", lambda: self.pick(True))
        menu.addAction("新建文件夹", lambda: self.create(path.parent))
        menu.addAction("在 Finder 中显示", lambda: self.reveal(path))
        menu.exec(self.grid.viewport().mapToGlobal(point))

    def reveal(self, path):
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def pick(self, copy):
        if self.busy or not self.grid.selectedIndexes():
            return
        selection = self.selection()
        dest = QFileDialog.getExistingDirectory(self.v, "复制到" if copy else "移动到", str(self.root))
        if dest:
            self.send(Path(dest).resolve(), copy, selection)

    def selection(self):
        paths = self.v.model.paths
        return [(paths[i], self.stamps[paths[i]]) for i in
                sorted(index.row() for index in self.grid.selectedIndexes())]

    def send(self, folder, copy=False, selection=None):
        if self.busy or not self.root:
            return
        if not folder.is_relative_to(self.root):
            self.notice("请选择项目内的目录")
            return
        chosen = self.selection() if selection is None else selection
        if not chosen:
            self.notice("请先选择图片")
            return
        requests = [Transfer(path, folder / path.name, identity) for path, identity in chosen]
        self.begin_transfer(requests, "复制" if copy else "移动")

    def undo(self):
        if self.history and not self.busy and not self.grid.dragging:
            entry = self.history[-1]
            if isinstance(entry, TrashBatch):
                self.restore_batch(entry)
            elif all(req.source.parent in self.folders for req in entry[0]):
                self.begin_transfer(entry[0], "撤销")
            else:
                self.notice("正在刷新目录，请稍后重试")

    def begin_transfer(self, requests, mode):
        self.busy = True
        self.mode = mode
        self.timer.stop()
        self.notice(f"正在{mode} {len(requests)} 张图片…")
        self.v.centralWidget().setEnabled(False)
        self.start(transfer, requests, mode == "复制")

    def finish_transfer(self, result):
        self.busy = False
        self.v.centralWidget().setEnabled(True)
        if isinstance(result, str):
            self.notice(result)
            self.refresh()
            return
        done, errors = result
        preferred = self.v.path
        if self.mode == "撤销":
            _, was_direct = self.history.pop()
            if errors:
                self.history.append(([req for req, _ in errors], was_direct))
            if done:
                preferred = done[0].target
                self.folder = preferred.parent
                self.direct = was_direct
                if self.search.text() and self.search.text().casefold() not in preferred.name.casefold():
                    with QSignalBlocker(self.search):
                        self.search.clear()
        elif self.mode == "移动" and done:
            self.history.append(([req.reverse() for req in done], self.direct))
            moved = {req.source for req in done}
            paths = self.v.model.paths
            row = self.grid.currentIndex().row()
            preferred = next((p for p in paths[row:] + paths[:row][::-1] if p not in moved), None)
        self.update_keys()
        message = (f"{self.mode}成功 {len(done)} 张" +
                    (f" · 跳过 {len(errors)} 张 · {errors[0][1]}" if errors else ""))
        self.timer.start()
        # Update the in-memory index immediately so the next key targets the next file.
        if done and self.mode != "复制" and all(req.target.parent in self.folders for req in done):
            for req in done:
                self.v.model.cache.pop(req.source, None)
                self.v.model.cache.pop(req.target, None)
                self.stamps.pop(req.source, None)
                self.stamps[req.target] = req.identity
            changed = {p.parent for req in done for p in (req.source, req.target)}
            for d in changed:
                self.folders[d] = []
            for p in self.stamps:
                if p.parent in changed:
                    self.folders[p.parent].append(p)
            for d in changed:
                self.folders[d].sort(key=self.sort_key)
            self.rebuild()
            self.render(preferred)
        else:
            self.refresh(preferred)
        self.grid.setFocus()
        self.notice(message)

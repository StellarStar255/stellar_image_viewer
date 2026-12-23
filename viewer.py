"""A folder-aware image viewer for PyQt6."""
import os
import re
import signal
import socket
import sys
from collections import OrderedDict
from pathlib import Path
from time import monotonic

from PyQt6.QtCore import (
    QAbstractListModel, QEvent, QModelIndex, QObject, QRunnable, QSize,
    QSocketNotifier, Qt, QThreadPool, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QIcon, QImage, QImageReader, QKeySequence, QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication, QFileDialog, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QListView, QMainWindow, QPushButton, QSplitter, QStackedWidget, QToolTip,
    QVBoxLayout, QWidget,
)

from project import Project
from update_ui import Updates

FORMATS = {bytes(fmt).decode() for fmt in QImageReader.supportedImageFormats()} - {"pdf"}
FORMATS.update({"jpe", "apng"})
THUMB = QSize(92, 68)
Role = Qt.ItemDataRole


def sort_key(path):
    return tuple(int(s) if s.isdecimal() else s
                 for s in re.split(r"(\d+)", path.name.casefold()))


def siblings(path):
    files = [path]
    with os.scandir(path.parent) as entries:
        for entry in entries:
            other = Path(entry.path)
            if other == path or other.suffix[1:].lower() not in FORMATS:
                continue
            try:
                if entry.is_file():
                    files.append(other)
            except OSError:
                continue
    return sorted(files, key=sort_key)


def decode(path, thumbnail=False):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if thumbnail:
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) > 184:
            reader.setScaledSize(size.scaled(184, 184, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(reader.errorString())
    if thumbnail:
        image = image.scaled(THUMB * 2, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    return image


class Results(QObject):
    ready = pyqtSignal(int, object, object)


class Job(QRunnable):
    def __init__(self, results, generation, func, *args):
        super().__init__()
        self.results = results
        self.generation = generation
        self.func = func
        self.args = args

    def run(self):
        try:
            value = self.func(*self.args)
        except Exception as exc:
            value = str(exc)
        self.results.ready.emit(self.generation, self.args[0], value)


class Pictures(QAbstractListModel):
    def __init__(self):
        super().__init__()
        self.paths = []
        self.cache = OrderedDict()
        self.pending = {}
        self.generation = 0
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.results = Results()
        self.results.ready.connect(self.received)
        blank = QPixmap(THUMB)
        blank.fill(Qt.GlobalColor.transparent)
        self.blank = QIcon(blank)

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsDragEnabled

    def replace(self, paths, retain=False):
        self.beginResetModel()
        self.generation += 1
        self.pool.clear()
        self.pending.clear()
        if not retain:
            self.cache.clear()
        self.paths = paths
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.paths)

    def data(self, index, role=Role.DisplayRole):
        if not index.isValid():
            return None
        path = self.paths[index.row()]
        if role == Role.DisplayRole:
            return path.name
        if role == Role.ToolTipRole:
            return str(path)
        if role == Role.DecorationRole:
            if path in self.cache:
                self.cache.move_to_end(path)
                return self.cache[path]
            if path not in self.pending:
                self.pending[path] = index.row()
                self.pool.start(Job(self.results, self.generation, decode, path, True),
                                len(self.pending))
            return self.blank

    def received(self, generation, path, value):
        if generation != self.generation:
            return
        row = self.pending.pop(path)
        icon = self.blank
        if isinstance(value, QImage):
            pixmap = QPixmap.fromImage(value)
            pixmap.setDevicePixelRatio(2)
            icon = QIcon(pixmap)
        self.cache[path] = icon
        if len(self.cache) > 256:
            self.cache.popitem(last=False)
        index = self.index(row)
        self.dataChanged.emit(index, index, [Role.DecorationRole])


class Canvas(QGraphicsView):
    zoomed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setDragMode(self.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(self.ViewportAnchor.AnchorUnderMouse)
        self.fitting = True

    def display(self, image):
        self.scene().clear()
        item = self.scene().addPixmap(QPixmap.fromImage(image))
        item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.setSceneRect(item.boundingRect())
        self.fit()

    def fit(self):
        if self.scene().items():
            area = self.viewport().size()
            self.zoom(min((area.width() - 4) / self.sceneRect().width(),
                          (area.height() - 4) / self.sceneRect().height(), 1), True)

    def zoom(self, scale, fitting=False):
        if not self.scene().items() or scale <= 0:
            return
        self.fitting = fitting
        factor = min(32, max(0.0001, scale)) / self.transform().m11()
        self.scale(factor, factor)
        self.zoomed.emit(f"{self.transform().m11():.0%}")

    def step(self, factor):
        self.zoom(self.transform().m11() * factor)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fitting:
            self.fit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.step(1.2 ** (delta / 120))
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if self.fitting:
            self.zoom(1)
        else:
            self.fit()
        event.accept()


class Viewer(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Stellar Image Viewer")
        self.resize(1120, 740)
        self.setAcceptDrops(True)
        self.folder_id = self.image_id = 0
        self.path = None
        self.model = Pictures()
        self.scans, self.images = QThreadPool(self), QThreadPool(self)
        self.scans.setMaxThreadCount(2)
        self.images.setMaxThreadCount(2)
        self.listed, self.loaded = Results(), Results()
        self.listed.ready.connect(self.set_folder)
        self.loaded.ready.connect(self.set_image)

        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QHBoxLayout()
        bar.setSpacing(5)
        bar.setContentsMargins(12, 9, 12, 9)
        layout.addLayout(bar)
        self.canvas = Canvas()
        self.counter = QLabel()
        self.info = QLabel()
        self.percent = QLabel()
        self.canvas.zoomed.connect(self.percent.setText)
        menu = self.menuBar().addMenu("图片")
        paste = QAction("粘贴图片文件", self)
        paste.setShortcuts(QKeySequence.StandardKey.Paste)
        paste.triggered.connect(self.paste_files)

        def button(name, keys, callback):
            action = QAction(name, self)
            action.setShortcuts([QKeySequence(key) for key in keys])
            action.triggered.connect(callback)
            menu.addAction(action)
            widget = QPushButton(name)
            widget.setToolTip(name + "  " + action.shortcut().toString(
                QKeySequence.SequenceFormat.NativeText))
            widget.clicked.connect(action.trigger)
            bar.addWidget(widget)
            return widget

        button("打开图片…", ["Ctrl+O"], self.choose)
        button("打开项目…", ["Ctrl+Shift+O"], lambda: self.project.choose())
        menu.addAction(paste)
        button("缩略图", ["Ctrl+B"], lambda: self.sidebar.setVisible(self.sidebar.isHidden()))
        self.prev = button("上一张", ["Left"], lambda: self.move_by(-1))
        self.next = button("下一张", ["Right"], lambda: self.move_by(1))
        bar.addWidget(self.counter)
        bar.addStretch()
        bar.addWidget(self.info)
        button("−", ["-", "Ctrl+-"], lambda: self.canvas.step(1/1.25))
        bar.addWidget(self.percent)
        button("＋", ["+", "=", "Ctrl+="], lambda: self.canvas.step(1.25))
        button("适应窗口", ["Ctrl+0"], self.canvas.fit)
        button("100%", ["Ctrl+1"], lambda: self.canvas.zoom(1))
        self.prev.setEnabled(False)
        self.next.setEnabled(False)

        split = QSplitter()
        split.setChildrenCollapsible(False)
        layout.addWidget(split, 1)
        self.sidebar = QListView()
        self.sidebar.setModel(self.model)
        self.sidebar.setUniformItemSizes(True)
        self.sidebar.setIconSize(THUMB)
        self.sidebar.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.sidebar.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar.selectionModel().currentChanged.connect(
            lambda index, _: self.selected(index) if not self.project.root else None)
        split.addWidget(self.sidebar)
        self.stack = QStackedWidget()
        shortcut = paste.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        self.message = QLabel(f"拖入图片，按 {shortcut} 粘贴图片文件，或点击「打开图片…」")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.message)
        self.stack.addWidget(self.canvas)
        self.welcome = self.message.text()
        split.addWidget(self.stack)
        split.setSizes([270, 850])
        split.setStretchFactor(1, 1)
        self.project = Project(self, split, layout, Job, FORMATS, sort_key)
        self.updates = Updates(self)
        self.setStyleSheet("""
            QWidget { background: #20232a; color: #edf0f6; font-size: 13px; }
            QPushButton { background: #323741; border-radius: 6px; padding: 7px 11px; }
            QPushButton:hover { background: #444e60; }
            QPushButton:pressed { background: #305da0; }
            QPushButton:disabled { color: #878f9c; }
            QListView { border: none; outline: none; padding: 5px; }
            QListView::item { padding: 6px; margin: 2px; border-radius: 6px; }
            QListView::item:hover { background: #303743; }
            QListView::item:selected { background: #285996; color: white; }
            QGraphicsView, QStackedWidget QLabel { background: #121419; border: none; }
            QStackedWidget QLabel { color: #b8c2d2; font-size: 16px; }
            QSplitter::handle { background: #363a42; width: 1px; }
        """)

    def closeEvent(self, event):
        if self.project.busy or self.updates.phase in ("download", "install"):
            event.ignore()
            return
        self.project.save()
        self.project.cancel.set()
        for pool in (self.scans, self.images, self.model.pool):
            pool.clear()
        super().closeEvent(event)

    def choose(self):
        patterns = " ".join("*." + fmt for fmt in sorted(FORMATS))
        name, _ = QFileDialog.getOpenFileName(
            self, "打开图片", str(self.path.parent) if self.path else "",
            f"图片 ({patterns});;所有文件 (*)")
        if name:
            self.open_path(name)

    def paste_files(self):
        mime = QApplication.clipboard().mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    path = Path(url.toLocalFile())
                    if path.suffix[1:].lower() in FORMATS and path.is_file():
                        self.open_path(path)
                        return
        QToolTip.showText(self.mapToGlobal(self.rect().center()), "请先复制一个支持的图片文件", self)

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            if url.isLocalFile():
                self.open_path(url.toLocalFile())
                event.acceptProposedAction()
                break

    def open_path(self, name):
        if self.project.busy or self.updates.phase in ("download", "install"):
            return
        path = Path(name).absolute()
        if path.is_dir():
            self.project.open(path)
            self.show()
            return
        self.project.leave(False)
        self.folder_id += 1
        self.scans.clear()
        self.path = None
        self.model.replace([path])
        self.sidebar.setCurrentIndex(self.model.index(0))
        self.scans.start(Job(self.listed, self.folder_id, siblings, path))
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def set_folder(self, generation, path, files):
        if generation != self.folder_id:
            return
        if isinstance(files, str):
            self.counter.setText("无法读取同目录列表")
            return
        if files == self.model.paths:
            return
        self.model.replace(files)
        index = self.model.index(files.index(path))
        self.sidebar.setCurrentIndex(index)
        self.sidebar.scrollTo(index, QListView.ScrollHint.PositionAtCenter)

    def move_by(self, delta):
        if self.project.busy or self.project.grid.dragging:
            return
        index = self.model.index(self.sidebar.currentIndex().row() + delta)
        if index.isValid():
            self.sidebar.setCurrentIndex(index)

    def selected(self, index):
        if not index.isValid():
            return
        row = index.row()
        count = len(self.model.paths)
        self.prev.setEnabled(row > 0)
        self.next.setEnabled(row + 1 < count)
        self.counter.setText(f"  {row + 1} / {count}")
        path = self.model.paths[row]
        if path == self.path:
            return
        self.path = path
        if self.project.root:
            self.project.location.setText(str(path.relative_to(self.project.root)))
            self.project.location.setToolTip(str(path))
        self.setWindowTitle(f"{path.name} — {path.parent.name} — Stellar Image Viewer")
        self.info.clear()
        self.percent.clear()
        self.message.setText("加载中…")
        self.stack.setCurrentWidget(self.message)
        self.canvas.scene().clear()
        self.image_id += 1
        self.images.clear()
        self.images.start(Job(self.loaded, self.image_id, decode, path))

    def set_image(self, generation, path, image):
        if generation != self.image_id:
            return
        if isinstance(image, str):
            self.message.setText(f"无法显示 {path.name}\n{image}")
            return
        self.info.setText(f"{image.width()} × {image.height()}  ")
        self.stack.setCurrentWidget(self.canvas)
        self.canvas.display(image)


class Application(QApplication):
    window = None
    pending = None

    def __init__(self, argv):
        super().__init__(argv)
        self.setWindowIcon(QIcon(str(Path(__file__).resolve().parent / "assets" / "Viewer.png")))

    def event(self, event):
        if event.type() == QEvent.Type.FileOpen and event.file():
            if self.window is None:
                self.pending = event.file()
            else:
                self.window.open_path(event.file())
            return True
        return super().event(event)


def run_with_interrupts(app):
    # Wake Qt even when the GUI is idle in its native event loop.
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.setblocking(False)
        writer.setblocking(False)
        notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read)
        deadline = 0.0

        def on_signal():
            nonlocal deadline
            for number in reader.recv(4096):
                if number != signal.SIGINT:
                    continue
                now = monotonic()
                if now < deadline:
                    if app.window.project.busy or app.window.updates.phase in ("download", "install"):
                        print("文件操作进行中，请稍后退出", file=sys.stderr)
                        return
                    notifier.setEnabled(False)
                    app.window.close()
                    app.exit(130)
                    return
                deadline = now + 2
                if sys.stderr:
                    print("\n请在 2 秒内再按一次 Ctrl+C 退出查看器", file=sys.stderr, flush=True)

        notifier.activated.connect(on_signal)
        previous_fd = signal.set_wakeup_fd(writer.fileno())
        previous_handler = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return app.exec()
        finally:
            notifier.setEnabled(False)
            signal.signal(signal.SIGINT, previous_handler)
            signal.set_wakeup_fd(previous_fd)


if __name__ == "__main__":
    app = Application(sys.argv)
    app.setApplicationName("Stellar Image Viewer")
    app.window = Viewer()
    if "--smoke-test" in app.arguments():
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            path = folder / "sample.png"
            image = QImage(64, 48, QImage.Format.Format_RGB32)
            image.fill(0x2866AA)
            if not image.save(str(path)):
                sys.exit(2)
            app.window.open_path(path)
            def check_window():
                w = app.window
                if (w.stack.currentWidget() == w.canvas and w.path in w.model.cache
                        and not w.windowIcon().pixmap(32).isNull()):
                    app.exit(0)
            timer = QTimer()
            timer.timeout.connect(check_window)
            timer.start(100)
            QTimer.singleShot(15000, lambda: app.exit(3))
            sys.exit(app.exec())
    filename = app.pending or next((a for a in app.arguments()[1:] if not a.startswith("-")), None)
    if filename:
        app.window.open_path(filename)
    else:
        app.window.show()
    QTimer.singleShot(1600, app.window.updates.startup)
    sys.exit(run_with_interrupts(app) if not getattr(sys, "frozen", False) else app.exec())

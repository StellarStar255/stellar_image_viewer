"""Qt front end for the update flow. Network and package operations run off the UI thread."""
import shutil
import sys
import tempfile
from pathlib import Path
from threading import Event, Thread

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
                             QProgressBar, QPushButton, QVBoxLayout)

import updater


class UpdateDialog(QDialog):
    locked = False

    def reject(self):
        if not self.locked:
            super().reject()


class Updates(QObject):
    completed = pyqtSignal(object)
    progress = pyqtSignal(int)

    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer = viewer
        self.settings = viewer.project.settings
        self.menu = viewer.menuBar().addMenu("更新")
        self.manual = self.menu.addAction("检查更新…", lambda: self.check(True))
        self.auto = self.menu.addAction("启动时检查更新")
        self.auto.setCheckable(True)
        self.auto.setChecked(self.settings.value("updates/auto", True, type=bool))
        self.auto.toggled.connect(lambda checked: self.settings.setValue("updates/auto", checked))
        self.dialog = UpdateDialog(viewer)
        self.dialog.setWindowTitle("Stellar Image Viewer · 软件更新")
        self.dialog.resize(510, 340)
        layout = QVBoxLayout(self.dialog)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.bar = QProgressBar()
        for widget in (self.title, self.notes, self.bar):
            layout.addWidget(widget)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.page = QPushButton("发布页面")
        self.page.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(updater.RELEASES + "/latest")))
        row.addWidget(self.page)
        row.addStretch()
        self.dismiss = QPushButton("关闭")
        self.dismiss.clicked.connect(self.dialog.reject)
        self.action = QPushButton()
        self.action.setStyleSheet("QPushButton { background: #2866be; color: white; }"
                                  "QPushButton:hover { background: #3378db; }")
        self.action.clicked.connect(self.perform)
        row.addWidget(self.dismiss)
        row.addWidget(self.action)
        self.dialog.rejected.connect(self.cancel)
        self.completed.connect(self.finish)
        self.progress.connect(self.bar.setValue)
        self.manual_check = False
        self.phase = "idle"
        self.work = None
        self.cancelled = Event()
        self.release = None

    def startup(self):
        if self.auto.isChecked() and self.phase == "idle":
            self.check(False)

    def show(self):
        self.dialog.open()
        self.dialog.raise_()

    def display(self, text, notes="", button=""):
        self.title.setText(text)
        self.notes.setPlainText(notes)
        self.notes.setVisible(bool(notes))
        self.dialog.resize(510, 340 if notes else 124)
        self.bar.setVisible(self.phase in ("checking", "download", "install"))
        self.bar.setRange(0, 100 if self.phase == "download" else 0)
        self.bar.setValue(0)
        self.dismiss.setText("取消下载" if self.phase == "download" else "关闭")
        self.dialog.locked = self.phase == "install"
        self.dismiss.setEnabled(not self.dialog.locked)
        self.action.setVisible(bool(button))
        self.action.setText(button)

    def start(self, func, *args):
        def worker():
            try:
                result = func(*args)
            except Exception as exc:
                result = exc
            try:
                self.completed.emit(result)
            except RuntimeError:
                pass  # Window was destroyed during an automatic check.
        Thread(target=worker, daemon=True).start()

    def check(self, manual):
        if self.phase not in ("checking", "download", "install"):
            self.manual_check = manual
            self.phase = "checking"
            self.release = None
            self.display(f"正在检查更新…   当前版本 {updater.VERSION}")
            self.start(updater.check)
        if manual:
            self.manual_check = True
            self.show()

    def cancel(self):
        if self.phase == "download":
            self.cancelled.set()

    def cleanup(self):
        if self.work:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None

    def perform(self):
        if self.phase == "error":
            self.check(True)
            return
        if self.phase != "available":
            return
        if self.viewer.project.busy or self.viewer.project.grid.dragging:
            self.title.setText("请等待图片操作结束，再点击更新。")
            return
        try:
            self.work = Path(tempfile.mkdtemp(prefix="stellar-viewer-update-")).resolve()
        except OSError as exc:
            self.title.setText(str(exc))
            return
        self.phase = "download"
        self.cancelled.clear()
        self.display("正在下载并校验 SHA-256…", self.release.notes)
        self.start(updater.download, self.release, self.work, self.progress.emit, self.cancelled)

    def finish(self, result):
        if self.phase == "download" and self.cancelled.is_set():
            self.cleanup()
            self.phase = "idle"
            self.display("已取消下载")
            return
        if isinstance(result, Exception):
            self.cleanup()
            self.phase = "error"
            self.display("更新未完成，请重试或从发布页面下载安装。", str(result), "重新检查")
            return
        if self.phase == "checking":
            if result is None:
                self.phase = "idle"
                self.display(f"未发现更新 · 当前版本 {updater.VERSION}")
                return
            self.release = result
            self.phase = "available"
            bundled = getattr(sys, "frozen", False)
            prompt = ("升级会重启应用并清空本次会话的撤销记录。" if bundled
                      else "当前为源码运行，请通过 Git 更新或下载正式安装包。")
            self.display(f"新版本 {result.version} · 当前 {updater.VERSION} · "
                         f"{result.package.size / 2**20:.1f} MB\n{prompt}",
                         result.notes, "下载并重启" if bundled else "")
            if not self.manual_check and not self.dialog.isVisible() and self.viewer.isVisible():
                self.show()
        elif self.phase == "download":
            project = self.viewer.project
            if project.busy or project.grid.dragging:
                self.finish(RuntimeError("有图片操作进行中，请稍后重试"))
                return
            project.save()
            project.settings.sync()
            if project.settings.status() != project.settings.Status.NoError:
                self.finish(RuntimeError("无法保存项目配置，已中止升级"))
                return
            self.phase = "install"
            self.display("正在安装，完成后自动重启。请按系统提示授权。", self.release.notes)
            self.start(updater.install, self.release, result, project.root or self.viewer.path)
        elif self.phase == "install":
            if updater.target() != "win":
                self.cleanup()
            self.phase = "done"
            self.dialog.accept()
            self.viewer.close()
            QApplication.quit()

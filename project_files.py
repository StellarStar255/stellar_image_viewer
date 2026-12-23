"""Project indexing and non-overwriting file operations. No Qt dependencies."""
import ctypes
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path


def stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"不是普通文件：{path.name}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def check_folder(root, folder):
    if not folder.is_relative_to(root) or folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError(f"目录已改变或超出项目：{folder}")


def scan(root, formats, sort_key, cancelled):
    folders, stamps, errors = {}, {}, []
    pending = [root]
    while pending:
        if cancelled.is_set():
            return None
        folder = pending.pop()
        children, pictures = [], []
        try:
            check_folder(root, folder)
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancelled.is_set():
                        return None
                    path = Path(entry.path)
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name != ".git":
                                children.append(path)
                        elif (path.suffix[1:].lower() in formats
                              and entry.is_file(follow_symlinks=False)):
                            stamps[path] = stamp(path)
                            pictures.append(path)
                    except OSError as exc:
                        errors.append(str(exc))
        except (OSError, ValueError) as exc:
            if folder == root:
                raise
            errors.append(str(exc))
            continue
        folders[folder] = sorted(pictures, key=sort_key)
        pending.extend(sorted(children, key=sort_key, reverse=True))
    return folders, stamps, errors


def new_folder(root, parent, name):
    check_folder(root, parent)
    if not name.strip() or name in (".", "..", ".git") or Path(name).name != name:
        raise ValueError("请输入单个有效的文件夹名称")
    path = parent / name
    path.mkdir()
    return path


@dataclass(frozen=True)
class Transfer:
    source: Path
    target: Path
    identity: tuple

    def reverse(self):
        return Transfer(self.target, self.source, self.identity)


def move_exclusive(src, dst):
    if sys.platform == "darwin":
        # RENAME_EXCL fails atomically if the destination exists, even on a racing create.
        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        if rename(os.fsencode(src), os.fsencode(dst), 4):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(dst))
    elif sys.platform.startswith("linux"):
        # renameat2 also handles directories, unlike link/unlink.
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        if rename(-100, os.fsencode(src), -100, os.fsencode(dst), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(dst))
    elif os.name == "nt":
        # A thumbnail reader may still hold the file without delete sharing.
        identity = src.lstat()
        for delay in (0.01, 0.03, 0.08, 0.16, 0):
            try:
                os.rename(src, dst)  # Windows refuses to replace an existing file.
                break
            except OSError as exc:
                if not delay or exc.winerror not in (32, 33):
                    raise
                time.sleep(delay)
                if not os.path.samestat(identity, src.lstat()):
                    raise ValueError("文件已被替换，请刷新后重试")
    else:
        os.link(src, dst, follow_symlinks=False)
        # On failure keep both links rather than risk deleting a replacement.
        src.unlink()


def transfer(root, requests, copy=False):
    done, errors = [], []
    for request in requests:
        src, dst = request.source, request.target
        try:
            check_folder(root, src.parent)
            check_folder(root, dst.parent)
            if src == dst:
                raise ValueError("已在目标目录")
            if stamp(src) != request.identity:
                raise ValueError("文件已变更，请刷新后确认")
            if copy:
                with src.open("rb") as source, dst.open("xb") as target:
                    try:
                        shutil.copyfileobj(source, target)
                        target.flush()
                        if stamp(src) != request.identity:
                            raise ValueError("复制期间源文件发生变化")
                    except Exception:
                        if os.path.samestat(os.fstat(target.fileno()), dst.lstat()):
                            dst.unlink()
                        raise
            else:
                move_exclusive(src, dst)
            done.append(request)
        except FileExistsError:
            errors.append((request, f"{dst.name}：目标已存在，未覆盖"))
        except (ValueError, OSError, RuntimeError) as exc:
            errors.append((request, f"{src.name}：{exc}"))
    return done, errors

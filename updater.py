"""Stable GitHub release discovery and verified, platform-specific installation."""
import ctypes
import hashlib
import json
import os
import platform
import plistlib
import re
import ssl
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import certifi

VERSION = "1.0.1"
REPO = "StellarStar255/stellar_image_viewer"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
APP = "Stellar Image Viewer.app"
TEAM = "3QCL9WNFBB"
LINUX_EXE = Path("/opt/stellar-image-viewer/StellarImageViewer")
MAX_SIZE = 512 * 1024 * 1024


def version_tuple(text):
    if not re.fullmatch(r"[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}", text):
        raise ValueError("版本号格式无效")
    return tuple(map(int, text.split(".")))


def target():
    arch = platform.machine().lower()
    if sys.platform == "darwin" and arch == "arm64":
        return "mac"
    if arch in ("x86_64", "amd64"):
        if sys.platform == "win32":
            return "win"
        if sys.platform == "linux":
            return "deb"
    raise ValueError("当前系统或处理器暂无匹配的安装包")


def asset_name(version, system):
    return {
        "mac": f"StellarImageViewer-{version}-macOS-arm64.dmg",
        "win": f"StellarImageViewer-{version}-Windows-x64-Setup.exe",
        "deb": f"stellar-image-viewer_{version}_ubuntu24.04_amd64.deb",
    }[system]


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    size: int
    sha: str


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    package: Asset
    checksums: Asset


def parse_release(data, current, system):
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = data["tag_name"]
    if not tag.startswith("v"):
        raise ValueError("发布标签无效")
    version = tag[1:]
    if version_tuple(version) <= version_tuple(current):
        return None

    def find(name, limit):
        matches = [a for a in data["assets"] if a["name"] == name]
        if len(matches) != 1:
            raise ValueError(f"安装附件不完整，请稍后重试：{name}")
        item = matches[0]
        url = f"{RELEASES}/download/{tag}/{name}"
        digest = item.get("digest") or ""
        if (item["browser_download_url"] != url or not 0 < item["size"] <= limit
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
            raise ValueError(f"发布附件信息无效：{name}")
        return Asset(name, url, item["size"], digest[7:])

    return Release(version, data.get("body") or "", find(asset_name(version, system), MAX_SIZE),
                   find("SHA256SUMS.txt", 65536))


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https" or dest.hostname not in (
                "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
            raise ValueError("下载地址异常")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    opener = build_opener(HTTPSHandler(context=context), GitHubRedirect())
    return opener.open(Request(url, headers={"User-Agent": f"StellarImageViewer/{VERSION}"}),
                       timeout=20)


def check(current=VERSION):
    with fetch(API) as response:
        data = json.loads(response.read(2 * 1024 * 1024))
    return parse_release(data, current, target())


def download(release, work, progress, cancelled):
    def receive(asset):
        path = work / asset.name
        digest = hashlib.sha256()
        total = 0
        try:
            with path.open("xb") as output, fetch(asset.url) as response:
                while True:
                    if cancelled.is_set():
                        raise InterruptedError("已取消更新")
                    chunk = response.read(128 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > asset.size:
                        raise ValueError("下载大小与发布信息不符")
                    output.write(chunk)
                    digest.update(chunk)
                    if asset == release.package:
                        progress(total * 100 // asset.size)
            if total != asset.size or digest.hexdigest() != asset.sha:
                raise ValueError("下载不完整或 SHA-256 校验失败")
            return path
        except FileExistsError:
            raise
        except Exception:
            path.unlink(missing_ok=True)
            raise

    manifest = receive(release.checksums).read_text(encoding="utf-8")
    entries = [line.split() for line in manifest.splitlines() if line.strip()]
    package = release.package
    if [e for e in entries if e[-1].lstrip("*") == package.name] != [[package.sha, package.name]]:
        raise ValueError("SHA256SUMS.txt 与发布信息不符")
    return receive(package)


def child_env():
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    if sys.platform.startswith("linux"):
        env.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in env:
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    return env


def run(*args, timeout=120):
    result = subprocess.run(list(map(str, args)), capture_output=True, env=child_env(),
                            timeout=timeout, text=True, errors="replace")
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} 执行失败 ({result.returncode}) " +
                           (result.stderr or result.stdout)[-350:])
    return result.stdout.strip()


def swap_mac(a, b):
    # RENAME_SWAP leaves both bundles intact even if the swap fails.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    if rename(os.fsencode(a), os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), "无法替换应用，请检查应用程序目录的写入权限")


def install_mac(package, version, app, args):
    if app.suffix != ".app" or not app.is_dir() or app.is_symlink():
        raise ValueError("请先将应用拷贝到可写的应用程序目录")
    run("/usr/bin/codesign", "--verify", "--strict", package)
    run("/usr/sbin/spctl", "-a", "-t", "open", "--context", "context:primary-signature", package)
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".viewer-") as tmp:
        staged = Path(tmp) / APP
        mount = package.parent / "mount"
        mount.mkdir()
        run("/usr/bin/hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", mount, package)
        try:
            run("/usr/bin/ditto", mount / APP, staged)
        finally:
            run("/usr/bin/hdiutil", "detach", mount)
        requirement = (f'anchor apple generic and identifier "com.stellar.imageviewer" '
                       f'and certificate leaf[subject.OU] = "{TEAM}"')
        run("/usr/bin/codesign", "--verify", "--strict", "--deep", "-R=" + requirement, staged)
        run("/usr/sbin/spctl", "-a", "-t", "execute", staged)
        info = plistlib.loads((staged / "Contents/Info.plist").read_bytes())
        if info["CFBundleShortVersionString"] != version:
            raise ValueError("应用版本与发布信息不符")
        run(staged / "Contents/MacOS/Stellar Image Viewer", "--smoke-test", timeout=40)
        swap_mac(staged, app)
        try:
            run("/usr/bin/open", "-n", app, "--args", *args)
        except Exception:
            swap_mac(staged, app)
            raise


def install_deb(package, version, exe, args):
    if exe != LINUX_EXE:
        raise ValueError("仅支持通过 DEB 安装的版本，请使用发布页安装")
    for field, value in (("Package", "stellar-image-viewer"), ("Architecture", "amd64"),
                         ("Version", version)):
        if run("/usr/bin/dpkg-deb", "-f", package, field) != value:
            raise ValueError(f"DEB 的 {field} 与发布信息不符")
    run("/usr/bin/pkexec", "/usr/bin/apt-get", "-y", "install", package, timeout=900)
    if run("/usr/bin/dpkg-query", "-W", "-f=${Version}", "stellar-image-viewer") != version:
        raise ValueError("软件包安装未完成")
    return subprocess.Popen([str(exe), *args], env=child_env(), start_new_session=True)


# The installed executable and Qt DLLs stay locked until the viewer exits.
# All variable values are passed as data, never interpolated into PowerShell.
WINDOWS_HELPER = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:VIEWER_EXE
$setup = $env:VIEWER_SETUP
$work = Split-Path $setup
$old = Get-Process -Id $env:VIEWER_PID -ErrorAction SilentlyContinue
if ($old -and !$old.WaitForExit(90000)) { exit 1 }
try {
    # Windows PowerShell may inherit a module path without Get-FileHash.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($setup)
        try {
            $digest = [System.BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')
        } finally { $stream.Dispose() }
    } finally { $sha.Dispose() }
    if ($digest -ne $env:VIEWER_HASH) {
        throw 'SHA-256 mismatch'
    }
    $dir = Split-Path $exe
    $p = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT','/NORESTART','/NOCLOSEAPPLICATIONS',('/DIR="' + $dir + '"') -Wait -PassThru
    if ($p.ExitCode -ne 0) { throw "Setup failed: $($p.ExitCode)" }
} catch {
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Stellar Image Viewer')
} finally {
    if ($env:VIEWER_REOPEN) {
        Start-Process -FilePath $exe -ArgumentList ('"' + $env:VIEWER_REOPEN + '"')
    } else { Start-Process -FilePath $exe }
    Remove-Item -LiteralPath $setup -Force
    Remove-Item -LiteralPath (Join-Path $work 'SHA256SUMS.txt') -Force
    [System.IO.Directory]::Delete($work)
}
"""


def install_windows(package, digest, exe, args):
    if exe.name.lower() != "stellarimageviewer.exe" or not (exe.parent / "unins000.exe").exists():
        raise ValueError("请先使用 Setup.exe 安装应用")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = dict(child_env(), VIEWER_SETUP=str(package), VIEWER_EXE=str(exe), VIEWER_HASH=digest,
               VIEWER_PID=str(os.getpid()), VIEWER_REOPEN=args[0] if args else "")
    subprocess.Popen([str(shell), "-NoProfile", "-NonInteractive", "-Command", WINDOWS_HELPER],
                     env=env, creationflags=subprocess.CREATE_NO_WINDOW, cwd=package.parent.parent)


def install(release, package, reopen):
    exe = Path(sys.executable).resolve()
    args = [str(reopen)] if reopen else []
    if not getattr(sys, "frozen", False):
        raise ValueError("源码运行时请通过 Git 更新")
    system = target()
    if (version_tuple(release.version) <= version_tuple(VERSION)
            or package.name != asset_name(release.version, system)
            or package.is_symlink() or package.stat().st_size != release.package.size):
        raise ValueError("安装包名称、大小或版本异常")
    with package.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != release.package.sha:
            raise ValueError("安装前 SHA-256 复核失败")
    if system == "mac":
        install_mac(package, release.version, exe.parents[2], args)
    elif system == "deb":
        install_deb(package, release.version, exe, args)
    else:
        install_windows(package, release.package.sha, exe, args)

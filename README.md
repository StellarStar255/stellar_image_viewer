# Stellar Image Viewer

用 PyQt6 查看本地图片。打开文件时显示大图，并按文件名自然排序列出同目录支持的图片。缩略图在后台按需生成，不递归子目录。重新打开图片可刷新列表。动图和多页图片只显示首帧或首页。

在 macOS 访达中选中图片，按 ⌘I，在“打开方式”中选择 Stellar Image Viewer，点击“全部更改…”。对需要关联的每种格式分别设置。

- 在 Finder 复制图片文件后，切到查看器按 ⌘V，直接从原位置打开。多选时打开首个支持的图片文件，并列出它所在文件夹的图片。不会移动或复制原文件。
- 单击缩略图或按 ← / → 切换图片
- 滚轮缩放，拖动平移，双击在适应窗口和 100% 之间切换
- ⌘O 打开图片，⌘B 显示或隐藏侧栏
- ⌘0 适应窗口，⌘1 显示 100%

## 从源码运行

在 macOS 上使用 Python 3.13 验证。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python viewer.py
```

终端里按一次 Ctrl+C 会提示确认，2 秒内再按一次即可退出。超时后重新计数。

也可在 viewer.py 后传入图片路径。支持的图片格式取决于 Qt 图片插件。

## 测试与 macOS 打包

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest
.venv/bin/python -m pip install 'pyinstaller>=6.15,<7'
.venv/bin/pyinstaller viewer.spec
```

应用生成在 `dist/Stellar Image Viewer.app`，供本机使用。

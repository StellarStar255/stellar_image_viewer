#!/bin/bash
set -euo pipefail
stage=build/deb
mkdir -p "$stage"/{DEBIAN,opt,usr/share/{applications,icons/hicolor/512x512/apps}} dist/release
cp -a dist/StellarImageViewer "$stage/opt/stellar-image-viewer"
python -c 'from PIL import Image; Image.open("assets/Viewer.png").resize((512,512)).save("build/deb/usr/share/icons/hicolor/512x512/apps/stellar-image-viewer.png")'
cat > "$stage/DEBIAN/control" <<'EOF'
Package: stellar-image-viewer
Version: 1.0.1
Architecture: amd64
Maintainer: StellarStar255 <17609819+StellarStar255@users.noreply.github.com>
Depends: libc6 (>= 2.39), libstdc++6, libglib2.0-0t64, libdbus-1-3, libfontconfig1, libegl1, libgl1, libx11-xcb1, libxkbcommon-x11-0, libxcb-cursor0, libxcb-icccm4, libxcb-keysyms1, libxcb-shape0, libxcb-xinerama0, libxcb-randr0, libxcb-sync1, libxcb-render-util0, libsm6, libice6, xdg-utils, pkexec
Description: Stellar Image Viewer
 Browse photos and organize image folders with project mode.
EOF
cat > "$stage/usr/share/applications/stellar-image-viewer.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Stellar Image Viewer
Exec=/opt/stellar-image-viewer/StellarImageViewer %f
Icon=stellar-image-viewer
Terminal=false
Categories=Graphics;Viewer;
MimeType=image/jpeg;image/png;image/gif;image/bmp;image/webp;image/tiff;image/svg+xml;
EOF
dpkg-deb --root-owner-group -Zxz -z3 --build "$stage" dist/release/stellar-image-viewer_1.0.1_ubuntu24.04_amd64.deb

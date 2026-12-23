#!/bin/bash
set -euo pipefail
: "${SIGN_ID:?Set SIGN_ID to a Developer ID Application identity}"
name="Stellar Image Viewer"
mkdir -p build
work=$(mktemp -d "$PWD/build/mac.XXXXXXXX")
out="$PWD/dist/release"
mkdir -p "$out"
python3 -m PyInstaller --noconfirm --workpath "$work/work" --distpath "$work/dist" viewer.spec
app="$work/dist/$name.app"
version=$(plutil -extract CFBundleShortVersionString raw "$app/Contents/Info.plist")
dmg="$work/StellarImageViewer-$version-macOS-$(uname -m).dmg"
find "$app/Contents" -type f \( -name "*.so" -o -name "*.dylib" \) -exec codesign --force --options runtime --timestamp --sign "$SIGN_ID" {} +
find "$app/Contents" -depth -type d -name '*.framework' -exec codesign --force --options runtime --timestamp --sign "$SIGN_ID" {} \;
codesign --force --timestamp --options runtime --sign "$SIGN_ID" "$app"
codesign --verify --deep --strict "$app"
"$app/Contents/MacOS/$name" --smoke-test
mkdir "$work/stage"
ditto "$app" "$work/stage/$name.app"
ln -s /Applications "$work/stage/Applications"
hdiutil create -volname "$name" -srcfolder "$work/stage" -format UDZO "$dmg"
codesign --force --timestamp --sign "$SIGN_ID" "$dmg"
xcrun notarytool submit "$dmg" --keychain-profile "${NOTARY_PROFILE:-notary}" --wait --output-format json > "$work/notary.json"
cat "$work/notary.json"
test "$(plutil -extract status raw "$work/notary.json")" = Accepted
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl -a -t open --context context:primary-signature -v "$dmg"
cp "$dmg" "$out/"

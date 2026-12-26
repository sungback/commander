#!/bin/sh
# macOS .app 빌드 후 .zip/.dmg 생성. 사용: packaging/build_mac.sh (venv 활성화 + pip install pyinstaller)
set -eu
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
if [ ! -x "$PYTHON" ]; then
  PYTHON="python3"
fi

VERSION="$("$PYTHON" - <<'EOF'
import tomllib
from pathlib import Path
from commander import __version__

py_ver = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
assert py_ver == __version__, f"version mismatch: pyproject={py_ver!r} != __init__={__version__!r}"
print(py_ver)
EOF
)"

rm -rf build/Commander.iconset build/Commander.icns build/commander.spec
mkdir -p build/Commander.iconset
SIGN_ID="${CODESIGN_IDENTITY:-$(security find-identity -v -p codesigning | sed -n 's/.*"\(Apple Development:[^"]*\)".*/\1/p' | head -n 1 || true)}"
clang -O2 -Wall -Wextra -Werror packaging/dir_size.c -o build/commander-dir-size
QT_QPA_PLATFORM=offscreen "$PYTHON" - <<'EOF'
from PySide6.QtWidgets import QApplication
from commander.app import app_icon
app = QApplication([])
for sz in (16, 32, 64, 128, 256, 512):
    app_icon(sz).pixmap(sz, sz).save(f"build/Commander.iconset/icon_{sz}x{sz}.png")
    app_icon(sz * 2).pixmap(sz * 2, sz * 2).save(f"build/Commander.iconset/icon_{sz}x{sz}@2x.png")
EOF
iconutil -c icns build/Commander.iconset -o build/Commander.icns
KO_QM=$(QT_QPA_PLATFORM=offscreen "$PYTHON" -c "from PySide6.QtCore import QLibraryInfo; from pathlib import Path; p = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)) / 'qtbase_ko.qm'; print(p if p.is_file() else '')")
if [ -z "$KO_QM" ] || [ ! -f "$KO_QM" ]; then
  echo "error: qtbase_ko.qm not found in PySide6 translations" >&2
  exit 1
fi

set -- \
  --specpath "$ROOT/build" \
  --windowed \
  --name commander \
  --icon "$ROOT/build/Commander.icns" \
  --osx-bundle-identifier com.sungback.commander \
  --add-binary "$ROOT/build/commander-dir-size:." \
  --paths "$ROOT/src" \
  --exclude-module PySide6.QtWebEngineCore \
  --exclude-module PySide6.QtQml \
  --exclude-module PySide6.Qt3DCore \
  --exclude-module PySide6.QtQuick \
  --add-data "$KO_QM:translations"
if [ -n "$SIGN_ID" ]; then
  set -- "$@" --codesign-identity "$SIGN_ID"
fi
"$PYTHON" -m PyInstaller.utils.cliutils.makespec "$@" "$ROOT/packaging/launcher.py"

VERSION="$VERSION" "$PYTHON" - <<'EOF'
import os
import re
from pathlib import Path

version = os.environ["VERSION"]
spec_path = Path("build/commander.spec")
text = spec_path.read_text(encoding="utf-8")
injection = (
    f"    version={version!r},\n"
    f"    info_plist={{\n"
    f"        'CFBundleShortVersionString': {version!r},\n"
    f"        'CFBundleVersion': {version!r},\n"
    f"        'NSHighResolutionCapable': True,\n"
    f"    }},\n"
)
updated, count = re.subn(
    r"(app\s*=\s*BUNDLE\()(.*?)(\n\))",
    lambda m: f"{m.group(1)}{m.group(2)}\n{injection}{m.group(3)}",
    text,
    count=1,
    flags=re.S,
)
assert count == 1, "failed to inject Info.plist version into build/commander.spec BUNDLE()"
spec_path.write_text(updated, encoding="utf-8")
EOF

"$PYTHON" -m PyInstaller --noconfirm "$ROOT/build/commander.spec"

BUNDLE_VER="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" dist/commander.app/Contents/Info.plist)"
if [ "$BUNDLE_VER" != "$VERSION" ]; then
  echo "error: CFBundleShortVersionString ($BUNDLE_VER) != expected ($VERSION)" >&2
  exit 1
fi
if [ -z "$(find dist/commander.app -name qtbase_ko.qm -print -quit)" ]; then
  echo "error: qtbase_ko.qm missing from dist/commander.app" >&2
  exit 1
fi

ditto -c -k --keepParent dist/commander.app dist/commander.zip
rm -rf dist/dmg && mkdir dist/dmg && cp -R dist/commander.app dist/dmg/
ln -s /Applications dist/dmg/Applications
rm -f dist/commander.dmg
hdiutil create -quiet -volname commander -srcfolder dist/dmg -ov -format UDZO dist/commander.dmg
rm -rf dist/dmg
if [ "${INSTALL_APP:-0}" = "1" ]; then
  rm -rf /Applications/commander.app
  ditto dist/commander.app /Applications/commander.app
  ls -lh dist/commander.zip dist/commander.dmg /Applications/commander.app
else
  ls -lh dist/commander.zip dist/commander.dmg
fi

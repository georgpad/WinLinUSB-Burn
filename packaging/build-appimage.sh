#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${1:-"$ROOT/dist"}
VERSION=$(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -c 'from winlinusb_burn import __version__; print(__version__)')
APPIMAGETOOL=${APPIMAGETOOL:-appimagetool}
command -v "$APPIMAGETOOL" >/dev/null 2>&1 || {
    echo "appimagetool is required (or set APPIMAGETOOL to its path)." >&2
    exit 1
}
python3 -c 'import PyInstaller, PyQt6' 2>/dev/null || {
    echo "Install the AppImage build requirements: python3 -m pip install -r packaging/appimage-requirements.txt" >&2
    exit 1
}

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
APPDIR="$STAGE/AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib/winlinusb-burn/source" \
    "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
    "$APPDIR/usr/share/doc/winlinusb-burn/licenses"

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}" python3 -m PyInstaller \
    --noconfirm --clean --windowed --name WinLinUSB-Burn \
    --distpath "$STAGE/dist" --workpath "$STAGE/work" --specpath "$STAGE" \
    --add-data "$ROOT/winlinusb_burn/data/winlinusb-burn.svg:winlinusb_burn/data" \
    "$ROOT/packaging/appimage_entry.py"
cp -a "$STAGE/dist/WinLinUSB-Burn/." "$APPDIR/usr/bin/"
cp -a "$ROOT/winlinusb_burn" "$APPDIR/usr/lib/winlinusb-burn/source/"
find "$APPDIR/usr/lib/winlinusb-burn/source" -type d -name __pycache__ -prune -exec rm -rf {} +
cp "$ROOT/LICENSE" "$ROOT/NOTICE" "$ROOT/README.md" "$ROOT/packaging/THIRD_PARTY_NOTICES.md" \
    "$APPDIR/usr/share/doc/winlinusb-burn/"
cp "$ROOT/packaging/winlinusb-burn.desktop" "$APPDIR/winlinusb-burn.desktop"
cp "$ROOT/winlinusb_burn/data/winlinusb-burn.svg" "$APPDIR/winlinusb-burn.svg"
cp "$ROOT/winlinusb_burn/data/winlinusb-burn.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/winlinusb-burn.svg"
mkdir -p "$APPDIR/usr/share/applications"
cp "$ROOT/packaging/winlinusb-burn.desktop" "$APPDIR/usr/share/applications/winlinusb-burn.desktop"
cat >"$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PATH="$HERE/usr/bin:$PATH"
exec "$HERE/usr/bin/WinLinUSB-Burn" "$@"
EOF
chmod 0755 "$APPDIR/AppRun"

PROBE="$STAGE/WinLinUSB-Burn-runtime-probe.AppImage"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$APPIMAGETOOL" "$APPDIR" "$PROBE"
RUNTIME_REVISION=$(APPIMAGE_EXTRACT_AND_RUN=1 "$PROBE" --appimage-version 2>&1 |
    sed -n 's|^AppImage runtime version: https://github.com/AppImage/type2-runtime/commit/||p')
if [ -z "$RUNTIME_REVISION" ]; then
    echo "Could not determine the AppImage type-2 runtime revision from the generated probe." >&2
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')
curl -fL --retry 2 \
    "https://raw.githubusercontent.com/python/cpython/v${PYTHON_VERSION}/LICENSE" \
    -o "$STAGE/Python-PSF-License.txt"
python3 "$ROOT/packaging/copy_runtime_licenses.py" \
    --format appimage \
    --output "$APPDIR/usr/share/doc/winlinusb-burn/licenses" \
    --python-license "$STAGE/Python-PSF-License.txt" \
    --app-root "$APPDIR/usr/bin/_internal" \
    --runtime-revision "$RUNTIME_REVISION"

mkdir -p "$OUT"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 \
    "$APPIMAGETOOL" "$APPDIR" "$OUT/WinLinUSB-Burn-${VERSION}-x86_64.AppImage"
BUILT_RUNTIME_REVISION=$(APPIMAGE_EXTRACT_AND_RUN=1 \
    "$OUT/WinLinUSB-Burn-${VERSION}-x86_64.AppImage" --appimage-version 2>&1 |
    sed -n 's|^AppImage runtime version: https://github.com/AppImage/type2-runtime/commit/||p')
if [ "$BUILT_RUNTIME_REVISION" != "$RUNTIME_REVISION" ]; then
    echo "AppImage runtime changed during the build; the bundled license references may be inaccurate." >&2
    exit 1
fi
printf 'Built %s\n' "$OUT/WinLinUSB-Burn-${VERSION}-x86_64.AppImage"

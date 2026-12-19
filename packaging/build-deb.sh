#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${1:-"$ROOT/dist"}
VERSION=$(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT" python3 -c 'from winlinusb_burn import __version__; print(__version__)')
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/winlinusb-burn"

mkdir -p \
    "$PKG/DEBIAN" \
    "$PKG/usr/bin" \
    "$PKG/usr/lib/winlinusb-burn" \
    "$PKG/usr/share/applications" \
    "$PKG/usr/share/doc/winlinusb-burn" \
    "$PKG/usr/share/doc/winlinusb-burn/licenses" \
    "$PKG/usr/share/icons/hicolor/scalable/apps"
cp -a "$ROOT/winlinusb_burn" "$PKG/usr/lib/winlinusb-burn/"
find "$PKG/usr/lib/winlinusb-burn" -type d -name __pycache__ -prune -exec rm -rf {} +
sed 's/^Exec=AppRun/Exec=winlinusb-burn/' "$ROOT/packaging/winlinusb-burn.desktop" \
    >"$PKG/usr/share/applications/winlinusb-burn.desktop"
cp "$ROOT/winlinusb_burn/data/winlinusb-burn.svg" "$PKG/usr/share/icons/hicolor/scalable/apps/winlinusb-burn.svg"
cp "$ROOT/LICENSE" "$ROOT/NOTICE" "$ROOT/README.md" "$ROOT/packaging/THIRD_PARTY_NOTICES.md" \
    "$PKG/usr/share/doc/winlinusb-burn/"
python3 "$ROOT/packaging/copy_runtime_licenses.py" \
    --format debian --output "$PKG/usr/share/doc/winlinusb-burn/licenses"

cat >"$PKG/usr/bin/winlinusb-burn" <<'EOF'
#!/bin/sh
export PYTHONPATH="/usr/lib/winlinusb-burn${PYTHONPATH:+:$PYTHONPATH}"
exec /usr/bin/python3 -m winlinusb_burn "$@"
EOF
cat >"$PKG/usr/bin/winlinusb-burn-cli" <<'EOF'
#!/bin/sh
export PYTHONPATH="/usr/lib/winlinusb-burn${PYTHONPATH:+:$PYTHONPATH}"
exec /usr/bin/python3 -m winlinusb_burn.cli "$@"
EOF
cat >"$PKG/usr/lib/winlinusb-burn/winlinusb-burn-helper" <<'EOF'
#!/usr/bin/python3
import os
import sys

sys.path.insert(0, "/usr/lib/winlinusb-burn")
from winlinusb_burn.helper import main

raise SystemExit(main())
EOF
chmod 0755 "$PKG/usr/bin/winlinusb-burn" "$PKG/usr/bin/winlinusb-burn-cli" "$PKG/usr/lib/winlinusb-burn/winlinusb-burn-helper"
find "$PKG" -type d -exec chmod 0755 {} +
find "$PKG" -type f -exec chmod 0644 {} +
chmod 0755 "$PKG/usr/bin/winlinusb-burn" "$PKG/usr/bin/winlinusb-burn-cli" "$PKG/usr/lib/winlinusb-burn/winlinusb-burn-helper"

cat >"$PKG/DEBIAN/control" <<EOF
Package: winlinusb-burn
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Maintainer: WinLinUSB-Burn contributors <noreply@github.com>
Depends: python3 (>= 3.10), python3-pyqt6, pkexec, util-linux
Suggests: 7zip, parted, dosfstools, ntfs-3g, wimtools, grub-pc-bin
Homepage: https://github.com/georgpad/WinLinUSB-Burn
Description: Create bootable USB drives from Linux and Windows ISO images
 WinLinUSB-Burn inspects ISO images and writes them to USB drives using raw,
 Windows installer, or extract modes.
EOF

mkdir -p "$OUT"
dpkg-deb --build --root-owner-group "$PKG" "$OUT/winlinusb-burn_${VERSION}_all.deb"
printf 'Built %s\n' "$OUT/winlinusb-burn_${VERSION}_all.deb"

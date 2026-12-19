# Third-party notices

WinLinUSB-Burn's original source code and artwork are licensed under Apache-2.0; see
the repository's `LICENSE` and `NOTICE`.

## Linux GUI binary dependencies

The AppImage bundles PyQt6, Qt 6, PyQt6-sip, and CPython. The Debian package
uses the corresponding system packages instead. Their license texts and
copyright notices are installed in the distribution's `licenses/` directory.
The package build records bundled versions where identified and upstream
source locations in `DEPENDENCY-SOURCES.txt`.

- **PyQt6**, copyright Riverbank Computing Limited, is GPL-3.0-only. The
  WinLinUSB-Burn source is Apache-2.0, which is compatible with GPLv3; redistribution
  of a binary containing GPL PyQt must still satisfy applicable GPLv3
  requirements. The exact release's source is available from the matching
  WinLinUSB-Burn release tag.
- **Qt 6** libraries are distributed under LGPL-3.0 in the PyQt6 wheels used
  by the AppImage. Qt is copyright The Qt Company Ltd. and other contributors.
  Bundled shared libraries remain separate files in the AppImage. To test a
  modified LGPL Qt library, extract the AppImage with `--appimage-extract`,
  replace the relevant library under
  `squashfs-root/usr/bin/_internal/PyQt6/Qt6/lib/`, and run
  `squashfs-root/AppRun`.
- **ICU**, bundled with Qt, is distributed under its Unicode license;
  its copyright and license text are included in `licenses/ICU-COPYRIGHT.txt`.
- The AppImage also bundles some host shared libraries. Their copyright and
  license files are included individually under `licenses/system/`, with
  package versions and source references in `DEPENDENCY-SOURCES.txt`.
- **PyQt6-sip** is BSD-2-Clause.
- **CPython** is distributed under the PSF license.
- **PyInstaller**, used to build the AppImage, is GPL-2.0-or-later with a
  bootloader exception. Its license and exception are included with the
  AppImage.
- The AppImage's type-2 runtime includes MIT-licensed runtime code and
  statically linked musl libc, libfuse, squashfuse, libzstd, and zlib. The
  runtime and each component's license text are included in the AppImage's
  `licenses/` directory, and their upstream source locations are listed in
  `DEPENDENCY-SOURCES.txt`.

The build attaches the WinLinUSB-Burn source archive to the same GitHub release as
the binaries. `DEPENDENCY-SOURCES.txt` in each package identifies the
upstream source locations for bundled components and records their versions
where known.

## UEFI:NTFS

WinLinUSB-Burn downloads the UEFI:NTFS image on demand from the Rufus project; the
image is not included in the `.deb` or AppImage. The UEFI:NTFS project marks
its source GPL-2.0. The ready-to-use image may contain additional components
with their own terms, so distributors should check the upstream notices and
corresponding source before bundling or redistributing that image.

Upstream references:

- [UEFI:NTFS source and license](https://github.com/pbatard/uefi-ntfs)
- [Rufus UEFI image directory](https://github.com/pbatard/rufus/tree/master/res/uefi)

WinLinUSB-Burn is an independent project and is not affiliated with Rufus.

# WinLinUSB-Burn

WinLinUSB-Burn creates bootable USB drives from Linux and Windows ISO images.

## Application preview

![WinLinUSB-Burn application interface](./docs/images/winlinusb-burn-preview.png)

## Linux packages

Build a Debian package with:

```sh
sudo apt install python3-pyqt6 python3-pyqt6.sip
packaging/build-deb.sh
```

The `.deb` is written to `dist/`. It requires Python 3.10 or later, PyQt6,
`pkexec`, and `util-linux`. Tools for Windows-media creation and inspection
(`7zip`, `parted`, `dosfstools`, `ntfs-3g`, `wimtools`, and `grub-pc-bin`)
are suggested and can be installed separately as needed.

Build an AppImage on x86_64 Debian/Ubuntu Linux with:

```sh
python3 -m pip install -r packaging/appimage-requirements.txt
# Install appimagetool from https://github.com/AppImage/AppImageKit/releases
packaging/build-appimage.sh
```

The AppImage is written to `dist/`. For a broadly compatible AppImage, build on
Ubuntu 22.04 or an older supported Linux release. It bundles the Python GUI
runtime; the host still needs system utilities such as `lsblk` and `pkexec` for
USB writing.

After changes are promoted to `main`, Release Please opens or updates a release
PR based on Conventional Commit messages. `feat:` triggers a minor release,
`fix:` or `perf:` a patch release, and `!` or `BREAKING CHANGE` a major release.
Docs, chores, CI, tests, and styles do not trigger a release. Review and merge
the release PR to create the version tag and GitHub release; this builds the
Debian package on Ubuntu 24.04 and the AppImage on Ubuntu 22.04, then attaches
both packages and a source archive. A `v*` tag can still be pushed manually to
build and publish a release.
The workflow's manual bump input overrides the version for a release detected
from commit history; it does not create a release when there are no releasable
commits. To force a release without one, include a `Release-As: x.y.z` footer in
a commit merged to `main`.

Launch the GUI with `winlinusb-burn [IMAGE.iso]` or the command-line interface with
`winlinusb-burn-cli`.

## Contributing

Open pull requests against `develop`; `main` is the release branch. Both
branches require pull requests and one approval. `@georgpad` is the sole code
owner and must approve changes before they can be merged. Repository
administrators can bypass the approval requirement through a pull request, but
direct pushes and force pushes remain blocked.

Use Conventional Commit titles for PRs: `feat:` for features, `fix:` for fixes
(including security fixes), `docs:` for documentation, and `!` or
`BREAKING CHANGE` for breaking changes. Release Please uses the commits merged
into `main` to determine the version bump; changes merged only into `develop`
do not release until they are promoted.

## Licensing

WinLinUSB-Burn's original code and artwork are licensed under Apache-2.0. The
AppImage bundles PyQt6 (GPL-3.0-only), Qt 6 (LGPL-3.0), PyQt6-sip
(BSD-2-Clause), and CPython (PSF license); the `.deb` relies on the equivalent
system packages. Third-party notices, license texts, and source references are
included in each package under `usr/share/doc/winlinusb-burn/`. The matching source
archive is attached to each tagged release.

UEFI:NTFS is downloaded from upstream at runtime and is not bundled in these
packages. See [third-party notices](./packaging/THIRD_PARTY_NOTICES.md) before
redistributing that image or changing the bundled dependencies.

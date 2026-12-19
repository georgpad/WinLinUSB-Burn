from __future__ import annotations

import argparse
import ctypes
import importlib.metadata
import os
import platform
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


def _copy_distribution_license(distribution_name: str, output: Path, filename: str) -> str:
    dist = importlib.metadata.distribution(distribution_name)
    candidates = [
        file
        for file in dist.files or ()
        if Path(str(file)).name.lower() in {"license", "license.txt", "copying.txt"}
    ]
    if not candidates:
        raise RuntimeError(f"No license file found in installed {distribution_name} distribution.")
    source = dist.locate_file(sorted(candidates, key=lambda path: len(str(path)))[0])
    shutil.copyfile(source, output / filename)
    return dist.version


def _download_license(url: str, output: Path, filename: str) -> None:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                license_text = response.read()
            break
        except urllib.error.URLError:
            if attempt == 2:
                raise
            time.sleep(2**attempt)
    if not license_text:
        raise RuntimeError(f"Empty license file from {url}")
    (output / filename).write_bytes(license_text)


def _copy_debian_copyright(source_patterns: tuple[str, ...], output: Path, filename: str) -> str:
    for pattern in source_patterns:
        matches = sorted(Path("/").glob(pattern.lstrip("/")))
        for source in matches:
            if source.is_file():
                shutil.copyfile(source, output / filename)
                return str(source)
    raise RuntimeError(f"Could not find Debian copyright metadata for {filename}.")


def _debian_version(package: str) -> str:
    architecture = subprocess.run(
        ["dpkg", "--print-architecture"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    result = subprocess.run(
        ["dpkg-query", "-W", "-f=${Version}", f"{package}:{architecture}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _dpkg_owner(path: str) -> list[str]:
    result = subprocess.run(
        ["dpkg-query", "-S", path],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return []
    return sorted({line.split(": ", 1)[0] for line in result.stdout.splitlines()})


def _icu_version(app_root: Path) -> tuple[int, ...]:
    libraries = sorted(app_root.rglob("libicuuc.so.*"))
    if not libraries:
        raise RuntimeError("Could not locate ICU shared library bundled with Qt.")
    library = libraries[0]
    major = int(library.name.rsplit(".", 1)[1])
    icu = ctypes.CDLL(str(library))
    get_version = getattr(icu, f"u_getVersion_{major}")
    version = (ctypes.c_uint8 * 4)()
    get_version(version)
    return tuple(version)


def _collect_appimage_system_copyrights(app_root: Path, output: Path) -> list[str]:
    if not shutil.which("dpkg-query") or not shutil.which("ldconfig"):
        raise RuntimeError("AppImage license collection requires a Debian/Ubuntu build host.")

    ldconfig = subprocess.run(
        ["ldconfig", "-p"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    host_libraries: dict[str, list[str]] = {}
    for line in ldconfig.splitlines():
        match = re.search(r"\s+(\S+) \([^)]*\) => (\S+)$", line)
        if match:
            host_libraries.setdefault(match.group(1), []).append(match.group(2))

    packages: set[str] = set()
    unmatched: list[str] = []
    for library in app_root.rglob("*.so*"):
        if not library.is_file() or not library.name.startswith("lib"):
            continue
        resolved = library.resolve()
        relative = resolved.relative_to(app_root.resolve()).as_posix()
        if relative.startswith("PyQt6/Qt6/") or library.name.startswith("libpython"):
            continue

        owners = []
        for host_path in host_libraries.get(library.name, []):
            owners = _dpkg_owner(host_path)
            if not owners:
                owners = _dpkg_owner(str(Path(host_path).resolve()))
            if owners:
                break
        if owners:
            packages.update(owners)
        else:
            unmatched.append(str(library.relative_to(app_root)))

    if unmatched:
        raise RuntimeError(
            "Could not identify copyright metadata for bundled shared libraries: "
            + ", ".join(sorted(unmatched))
        )

    os_release = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            os_release[key] = value.strip('"')
    except OSError:
        pass
    distro_id = os_release.get("ID")
    codename = os_release.get("VERSION_CODENAME", "")
    if distro_id not in {"ubuntu", "debian"} or not codename:
        raise RuntimeError("AppImage license collection supports Debian- and Ubuntu-based builders.")
    source_domain = "packages.ubuntu.com" if distro_id == "ubuntu" else "packages.debian.org"

    system_dir = output / "system"
    entries = []
    for package in sorted(packages):
        package_name = package.split(":", 1)[0]
        copyright_path = Path("/usr/share/doc") / package_name / "copyright"
        if not copyright_path.is_file():
            raise RuntimeError(f"Missing copyright file for bundled system library package {package_name}.")
        destination = system_dir / package_name / "copyright"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(copyright_path, destination)
        source_result = subprocess.run(
            ["dpkg-query", "-W", "-f=${source:Package} ${Version}", package],
            check=True,
            capture_output=True,
            text=True,
        )
        source_package, _, version = source_result.stdout.strip().partition(" ")
        source_package = source_package or package
        source_url = f"https://{source_domain}/source/{codename}/{source_package}"
        entries.append(
            f"Bundled system package {package} {version}; copyright: "
            f"licenses/system/{package_name}/copyright; source: {source_url}"
        )

    icu_version = _icu_version(app_root)
    icu_major, icu_minor = icu_version[:2]
    icu_tag = f"release-{icu_major}-{icu_minor}"
    icu_license_url = (
        f"https://raw.githubusercontent.com/unicode-org/icu/{icu_tag}/icu4c/LICENSE"
    )
    _download_license(icu_license_url, output, "ICU-COPYRIGHT.txt")
    entries.append(
        f"ICU {'.'.join(map(str, icu_version))} bundled with Qt; "
        "copyright: licenses/ICU-COPYRIGHT.txt; "
        f"source: https://github.com/unicode-org/icu/tree/{icu_tag}/icu4c"
    )
    return entries


def _collect_appimage_runtime_licenses(output: Path, runtime_revision: str) -> list[str]:
    licenses = (
        (
            "AppImage type-2 runtime",
            f"https://raw.githubusercontent.com/AppImage/type2-runtime/{runtime_revision}/LICENSE",
            "AppImage-type2-runtime-MIT.txt",
            f"https://github.com/AppImage/type2-runtime/tree/{runtime_revision}",
        ),
        (
            "musl libc",
            "https://raw.githubusercontent.com/ifduyue/musl/master/COPYRIGHT",
            "musl-COPYRIGHT.txt",
            "https://git.musl-libc.org/cgit/musl/tree/COPYRIGHT",
        ),
        (
            "libfuse",
            "https://raw.githubusercontent.com/libfuse/libfuse/master/LGPL2.txt",
            "libfuse-LGPL-2.1.txt",
            "https://github.com/libfuse/libfuse",
        ),
        (
            "squashfuse",
            "https://raw.githubusercontent.com/vasi/squashfuse/master/LICENSE",
            "squashfuse-LICENSE.txt",
            "https://github.com/vasi/squashfuse",
        ),
        (
            "libzstd",
            "https://raw.githubusercontent.com/facebook/zstd/dev/LICENSE",
            "zstd-LICENSE.txt",
            "https://github.com/facebook/zstd",
        ),
        (
            "zlib",
            "https://raw.githubusercontent.com/madler/zlib/develop/LICENSE",
            "zlib-LICENSE.txt",
            "https://github.com/madler/zlib",
        ),
    )
    entries = []
    for name, license_url, filename, source_url in licenses:
        _download_license(license_url, output, filename)
        revision = f" ({runtime_revision})" if name == "AppImage type-2 runtime" else ""
        entries.append(
            f"{name}{revision}, statically linked in the AppImage type-2 runtime; "
            f"copyright/license: licenses/{filename}; source: {source_url}"
        )
    return entries


def _write_sources_file(output: Path, format_name: str, versions: list[str]) -> None:
    sources = []
    if format_name == "appimage":
        for package, version in (
            ("PyQt6", importlib.metadata.version("PyQt6")),
            ("PyQt6-sip", importlib.metadata.version("PyQt6-sip")),
            ("PyInstaller", importlib.metadata.version("PyInstaller")),
        ):
            sources.append(
                f"{package} {version}: https://pypi.org/project/{package}/{version}/#files"
            )
        qt_version = importlib.metadata.version("PyQt6-Qt6")
        qt_series = ".".join(qt_version.split(".")[:2])
        sources.extend(
            [
                f"Qt {qt_version}: https://download.qt.io/official_releases/qt/{qt_series}/"
                f"{qt_version}/single/qt-everywhere-src-{qt_version}.tar.xz",
                f"CPython {platform.python_version()}: "
                f"https://github.com/python/cpython/tree/v{platform.python_version()}",
            ]
        )
    else:
        os_release = {}
        try:
            for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition("=")
                os_release[key] = value.strip('"')
        except OSError:
            pass
        codename = os_release.get("VERSION_CODENAME", "")
        if os_release.get("ID") == "ubuntu" and codename:
            for package in ("pyqt6", "pyqt6-sip", "qt6-base", "python3-defaults"):
                sources.append(
                    f"{package}: https://packages.ubuntu.com/source/{codename}/{package}"
                )
        else:
            sources.append("See the distribution copyright files included with this package.")

    text = (
        "Dependency versions (where identified) and upstream source locations:\n\n"
        + "\n".join(f"- {entry}" for entry in versions)
        + "\n\nSource code:\n"
        + "\n".join(f"- {entry}" for entry in sources)
        + "\n"
    )
    (output / "DEPENDENCY-SOURCES.txt").write_text(text, encoding="utf-8")


def copy_appimage_licenses(
    output: Path, python_license: Path, app_root: Path, runtime_revision: str
) -> list[str]:
    versions = [
        f"PyQt6 {_copy_distribution_license('PyQt6', output, 'PyQt6-GPL-3.0.txt')} "
        "(GPL-3.0-only)",
        f"Qt 6 {_copy_distribution_license('PyQt6-Qt6', output, 'Qt6-LGPL-3.0.txt')} "
        "(LGPL-3.0)",
        f"PyQt6-sip {_copy_distribution_license('PyQt6-sip', output, 'PyQt6-sip-BSD-2-Clause.txt')} "
        "(BSD-2-Clause)",
        f"PyInstaller {_copy_distribution_license('PyInstaller', output, 'PyInstaller-COPYING.txt')} "
        "(GPL-2.0-or-later with bootloader exception)",
        f"CPython {platform.python_version()} (PSF license)",
    ]
    if not python_license.is_file():
        raise RuntimeError(f"CPython license file not found: {python_license}")
    shutil.copyfile(python_license, output / "Python-PSF-License.txt")
    versions.extend(_collect_appimage_system_copyrights(app_root, output))
    versions.extend(_collect_appimage_runtime_licenses(output, runtime_revision))
    return versions


def copy_debian_licenses(output: Path) -> list[str]:
    entries = [
        (
            "PyQt6",
            ("usr/share/doc/python3-pyqt6/copyright",),
            "PyQt6-Debian-COPYRIGHT.txt",
        ),
        (
            "PyQt6-sip",
            ("usr/share/doc/python3-pyqt6.sip/copyright",),
            "PyQt6-sip-Debian-COPYRIGHT.txt",
        ),
        (
            "Qt 6",
            ("usr/share/doc/libqt6core6*/copyright", "usr/share/doc/libqt6core6t64/copyright"),
            "Qt6-Debian-COPYRIGHT.txt",
        ),
        (
            "CPython",
            ("usr/share/doc/python3/copyright",),
            "Python-Debian-COPYRIGHT.txt",
        ),
    ]
    versions = []
    for name, patterns, filename in entries:
        source = _copy_debian_copyright(patterns, output, filename)
        package = {
            "PyQt6": "python3-pyqt6",
            "PyQt6-sip": "python3-pyqt6.sip",
            "Qt 6": "libqt6core6t64",
            "CPython": "python3",
        }[name]
        try:
            version = _debian_version(package)
        except subprocess.CalledProcessError:
            fallback = {
                "Qt 6": "libqt6core6",
            }.get(name)
            version = _debian_version(fallback) if fallback else "version provided by the target distribution"
        versions.append(f"{name}: {version}; copyright metadata: {source}")
    return versions


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--format", choices=("appimage", "debian"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python-license", type=Path)
    parser.add_argument("--app-root", type=Path)
    parser.add_argument("--runtime-revision")
    args = parser.parse_args()

    args.output.mkdir(parents=True, exist_ok=True)
    if args.format == "appimage":
        if args.python_license is None:
            parser.error("--python-license is required for AppImage builds")
        if args.app_root is None:
            parser.error("--app-root is required for AppImage builds")
        if args.runtime_revision is None:
            parser.error("--runtime-revision is required for AppImage builds")
        versions = copy_appimage_licenses(
            args.output, args.python_license, args.app_root, args.runtime_revision
        )
    else:
        versions = copy_debian_licenses(args.output)

    _write_sources_file(args.output, args.format, versions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

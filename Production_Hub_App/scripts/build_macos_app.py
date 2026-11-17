#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import importlib.metadata
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from build_native_video import build as build_native_video
from ensure_codesign_identity import IDENTITY_NAME, signing_identity


APP_NAME = "Production Hub"
BUNDLE_ID = "org.icas.productionhub"
REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = Path(__file__).resolve().parents[1]
DIST_ROOT = APP_ROOT / "dist"
BUILD_ROOT = APP_ROOT / ".build" / "macos"
INSTALL_TARGET = Path("/Applications/Production Hub.app")
ICON_SOURCE = APP_ROOT / "Production_hub.icon"
ICON_OUTPUT = APP_ROOT / "assets" / "ProductionHub.icns"
IC_TOOL = Path("/Applications/Xcode.app/Contents/Applications/Icon Composer.app/Contents/Executables/ictool")


class BuildError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def run(
    command: list[str],
    *,
    cwd: Path | None = None,
    stream_output: bool = False,
) -> subprocess.CompletedProcess[str]:
    if stream_output:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        output: list[str] = []
        assert process.stdout is not None
        for line in process.stdout:
            output.append(line)
            print(line, end="", flush=True)
        returncode = process.wait()
        stdout = "".join(output)
        if returncode != 0:
            raise BuildError(f"Command failed: {' '.join(command)}\n{stdout.strip()}")
        return subprocess.CompletedProcess(command, returncode, stdout, "")

    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    if result.returncode != 0:
        details = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part)
        raise BuildError(f"Command failed: {' '.join(command)}\n{details}")
    return result


def install_dependencies() -> None:
    log("Installing Python dependencies...")
    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-r",
            str(APP_ROOT / "requirements.txt"),
            "-r",
            str(APP_ROOT / "requirements-build.txt"),
        ],
        stream_output=True,
    )


def require_pyinstaller() -> None:
    if importlib.util.find_spec("PyInstaller") is None:
        raise BuildError(
            "PyInstaller is not installed. Run:\n"
            "  python3 Production_Hub_App/scripts/build_macos_app.py --install-deps --install\n"
            "or install build dependencies with:\n"
            "  python3 -m pip install -r Production_Hub_App/requirements.txt -r Production_Hub_App/requirements-build.txt"
        )


def reject_obsolete_pathlib_backport() -> None:
    try:
        distribution = importlib.metadata.distribution("pathlib")
    except importlib.metadata.PackageNotFoundError:
        return
    location = distribution.locate_file("")
    raise BuildError(
        "The active Python environment has the obsolete 'pathlib' backport installed. "
        "PyInstaller cannot build with this package present because pathlib is already "
        "part of Python 3.\n\n"
        f"Python executable: {sys.executable}\n"
        f"pathlib package location: {location}\n\n"
        "Remove it from this Python environment, then rerun the build:\n"
        f"  {sys.executable} -m pip uninstall pathlib\n\n"
        "Alternatively, build from a clean virtual environment so PyInstaller does not see "
        "global site-packages."
    )


def ensure_icon() -> Path:
    if ICON_OUTPUT.exists():
        log(f"Using existing icon: {ICON_OUTPUT}")
        return ICON_OUTPUT
    if not ICON_SOURCE.exists():
        raise BuildError(f"Missing Icon Composer source: {ICON_SOURCE}")
    if not IC_TOOL.exists():
        raise BuildError(
            "Apple Icon Composer's ictool was not found. Install Xcode with Icon Composer, "
            f"or place an exported icon at {ICON_OUTPUT}."
        )
    ICON_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    try:
        log("Rendering app icon...")
        render_icns_from_icon(ICON_SOURCE, ICON_OUTPUT)
    except BuildError as exc:
        raise BuildError(
            "Could not render Production_hub.icon with Apple's ictool, so the build stopped "
            "instead of falling back to the flat PNG.\n\n"
            "Open Production_Hub_App/Production_hub.icon in Icon Composer, re-save it, then rerun this script. "
            f"If your Icon Composer version can export a macOS .icns file, save it as {ICON_OUTPUT}.\n\n"
            f"ictool/iconutil details:\n{exc}"
        ) from exc
    return ICON_OUTPUT


def render_icns_from_icon(source: Path, output: Path) -> None:
    variants = [
        ("icon_16x16.png", 16, 1),
        ("icon_16x16@2x.png", 16, 2),
        ("icon_32x32.png", 32, 1),
        ("icon_32x32@2x.png", 32, 2),
        ("icon_128x128.png", 128, 1),
        ("icon_128x128@2x.png", 128, 2),
        ("icon_256x256.png", 256, 1),
        ("icon_256x256@2x.png", 256, 2),
        ("icon_512x512.png", 512, 1),
        ("icon_512x512@2x.png", 512, 2),
    ]
    with tempfile.TemporaryDirectory(prefix="production-hub-icon-") as temp_dir:
        iconset = Path(temp_dir) / "ProductionHub.iconset"
        iconset.mkdir()
        for filename, width, scale in variants:
            run(
                [
                    str(IC_TOOL),
                    str(source),
                    "--export-image",
                    "--output-file",
                    str(iconset / filename),
                    "--platform",
                    "macOS",
                    "--rendition",
                    "Default",
                    "--width",
                    str(width),
                    "--height",
                    str(width),
                    "--scale",
                    str(scale),
                ]
            )
        run(["iconutil", "--convert", "icns", "--output", str(output), str(iconset)])


def stage_remote_pages() -> Path:
    log("Packaging remote HTML pages...")
    staging = BUILD_ROOT / "remote_pages"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    copied = 0
    for html_file in sorted(REPO_ROOT.rglob("*.html")):
        relative = html_file.relative_to(REPO_ROOT)
        if relative.parts and relative.parts[0] == "Production_Hub_App":
            continue
        destination = staging / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(html_file, destination)
        copied += 1
    if copied == 0:
        raise BuildError("No remote HTML pages were found to package.")
    log(f"Packaged {copied} remote HTML page(s).")
    return staging


def build_app(
    icon_path: Path,
    remote_pages: Path,
    native_video_bridge: Path,
    codesign_identity: str,
) -> Path:
    log("Checking build environment...")
    require_pyinstaller()
    reject_obsolete_pathlib_backport()
    pyinstaller_work = BUILD_ROOT / "pyinstaller"
    spec_path = BUILD_ROOT / "spec"
    for directory in (pyinstaller_work, spec_path):
        directory.mkdir(parents=True, exist_ok=True)
    setup_directory = BUILD_ROOT / "stream_deck_setup"
    run([sys.executable, str(APP_ROOT / "scripts" / "export_stream_deck.py"), str(setup_directory)])
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name",
        APP_NAME,
        "--osx-bundle-identifier",
        BUNDLE_ID,
        "--icon",
        str(icon_path),
        "--paths",
        str(APP_ROOT),
        "--distpath",
        str(DIST_ROOT),
        "--workpath",
        str(pyinstaller_work),
        "--specpath",
        str(spec_path),
        "--add-data",
        f"{remote_pages}:remote_pages",
        "--add-data",
        f"{icon_path}:assets",
        "--add-data",
        f"{APP_ROOT / 'stream_deck'}:stream_deck",
        "--add-data",
        f"{setup_directory}:stream_deck_setup",
        "--add-binary",
        f"{native_video_bridge}:ProductionHubNative",
        "--collect-all",
        "mido",
        "--collect-all",
        "rtmidi",
        # The pooled ProPresenter client is httpx; certifi ships its CA bundle
        # as a data file, which PyInstaller only includes when told to.
        "--collect-all",
        "httpx",
        "--collect-all",
        "httpcore",
        "--collect-all",
        "certifi",
        "--hidden-import",
        "mido.backends.rtmidi",
        "--hidden-import",
        "rtmidi",
        "--hidden-import",
        "rtmidi._rtmidi",
        "--hidden-import",
        "objc",
        "--hidden-import",
        "Quartz",
        "--hidden-import",
        "CoreML",
        "--hidden-import",
        "Vision",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
    ]
    # Deliberately not passing --codesign-identity to PyInstaller. It signs with
    # --timestamp, which asks Apple's timestamp authority to co-sign and fails
    # the whole build when that round-trip is unhappy ("timestamps differ by N
    # seconds - check your system clock", even with an accurate clock). A secure
    # timestamp only matters for notarised distribution, so a local identity
    # gains nothing from the network dependency. finalize_bundle_icon re-signs
    # the finished bundle with the persistent identity instead -- which it has
    # to do anyway, because PyInstaller signs before the Info.plist is complete.
    command.append(str(APP_ROOT / "main.py"))
    log("Building Production Hub.app with PyInstaller...")
    run(command, cwd=APP_ROOT, stream_output=True)
    app_path = DIST_ROOT / f"{APP_NAME}.app"
    if not app_path.exists():
        raise BuildError(f"PyInstaller finished, but {app_path} was not created.")
    log("Finalizing app bundle...")
    finalize_bundle_icon(app_path, icon_path, codesign_identity)
    return app_path


def codesign_command(app_path: Path, identity: str) -> list[str]:
    command = [
        "/usr/bin/codesign",
        "--force",
        "--deep",
        "--sign",
        identity,
    ]
    if identity.startswith("Developer ID Application"):
        command.extend(["--timestamp", "--options", "runtime"])
    command.append(str(app_path))
    return command


def finalize_bundle_icon(
    app_path: Path,
    icon_path: Path,
    codesign_identity: str,
) -> None:
    resources = app_path / "Contents" / "Resources"
    resources.mkdir(parents=True, exist_ok=True)
    shutil.copy2(icon_path, resources / "ProductionHub.icns")
    assets = resources / "assets"
    assets.mkdir(exist_ok=True)
    shutil.copy2(icon_path, assets / "ProductionHub.icns")

    info_plist = app_path / "Contents" / "Info.plist"
    with info_plist.open("rb") as handle:
        info = plistlib.load(handle)
    info["CFBundleDisplayName"] = APP_NAME
    info["CFBundleName"] = APP_NAME
    info["CFBundleIdentifier"] = BUNDLE_ID
    info["CFBundleIconFile"] = "ProductionHub"
    info["CFBundleIconName"] = "ProductionHub"
    info["NSHighResolutionCapable"] = True
    info["NSCameraUsageDescription"] = (
        "Production Hub views the directly connected PTZ camera for framing diagnostics and future assisted tracking."
    )
    info["NSLocalNetworkUsageDescription"] = (
        "Production Hub receives the Audience Cam over NDI on the local production network."
    )
    info["NSBonjourServices"] = ["_ndi._tcp", "_ndi._udp"]
    info["NSCameraUseContinuityCameraDeviceType"] = True
    info["LSMultipleInstancesProhibited"] = True
    with info_plist.open("wb") as handle:
        plistlib.dump(info, handle)
    run(["/usr/bin/touch", str(app_path)])
    # PyInstaller signs before we apply the final bundle metadata. Re-sign the
    # completed artifact so Gatekeeper validates the exact plist and resources
    # that are delivered. A persistent identity gives every release a compatible
    # designated requirement, allowing macOS to retain privacy permissions.
    run(codesign_command(app_path, codesign_identity))


def install_app(app_path: Path, target: Path) -> Path:
    target = target.expanduser()
    if target.suffix != ".app":
        target = target / app_path.name
    log(f"Installing app to {target}...")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(app_path, target, symlinks=True)
    run(["/usr/bin/touch", str(target)])
    return target


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build and install Production Hub.app for macOS.")
    parser.add_argument("--install", action="store_true", help="Deprecated; install is now the default.")
    parser.add_argument("--no-install", action="store_true", help="Build only and leave the app in Production_Hub_App/dist.")
    parser.add_argument(
        "--install-destination",
        type=Path,
        default=INSTALL_TARGET,
        help="Destination .app path or folder. Defaults to /Applications/Production Hub.app.",
    )
    parser.add_argument("--install-deps", action="store_true", help="Install runtime and build dependencies before building.")
    parser.add_argument("--icon-only", action="store_true", help="Only generate assets/ProductionHub.icns from Production_hub.icon.")
    parser.add_argument(
        "--codesign-identity",
        default=os.environ.get("PRODUCTION_HUB_CODESIGN_IDENTITY", ""),
        help=(
            "Persistent Keychain code-signing identity. Defaults to "
            "PRODUCTION_HUB_CODESIGN_IDENTITY, then to the local "
            f"{IDENTITY_NAME!r} identity, then to ad-hoc signing (-)."
        ),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        icon_path = ensure_icon()
        if args.icon_only:
            print(f"Icon ready: {icon_path}")
            return 0
        if args.install_deps:
            install_dependencies()
        log("Building the in-process NDI receiver bridge…")
        native_video_bridge = build_native_video()
        remote_pages = stage_remote_pages()
        # Prefer an explicit identity, then the persistent local one, and only
        # then ad-hoc.  Ad-hoc signatures name one exact build, so every rebuild
        # reads as a new application and macOS silently drops its privacy grants.
        codesign_identity = str(args.codesign_identity or "").strip() or signing_identity()
        if codesign_identity == "-":
            log(
                "WARNING: Ad-hoc release signing cannot retain macOS privacy permissions "
                "across rebuilds. Create the persistent identity once with "
                "`python3 Production_Hub_App/scripts/ensure_codesign_identity.py --create`, "
                "or pass --codesign-identity."
            )
        else:
            log(f"Signing installed releases with persistent identity: {codesign_identity}")
        app_path = build_app(
            icon_path,
            remote_pages,
            native_video_bridge,
            codesign_identity,
        )
        print(f"Built: {app_path}")
        if not args.no_install:
            installed = install_app(app_path, args.install_destination)
            print(f"Installed: {installed}")
        return 0
    except BuildError as exc:
        print(f"Build failed:\n{exc}", file=sys.stderr)
        return 1
    except PermissionError as exc:
        print(
            "Build failed because macOS denied file access. If this happened while installing to /Applications, "
            "rerun the same command with sudo or choose a user-writable --install-destination.",
            file=sys.stderr,
        )
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

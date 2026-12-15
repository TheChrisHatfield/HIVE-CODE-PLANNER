"""Bundled Hive Chat Capture extension: package, install, and browser setup.

Browsers cannot add an unpacked extension silently. This module copies the bundled
extension to a stable folder, finds installed Chromium browsers, and starts the chosen
one. The user opens the extensions page, then clicks Developer mode → Load unpacked once.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import NamedTuple

EXTENSION_DIR_NAME = "hive-chat-capture"
KEEP_OPEN_NOTE = "Keep Hive open while you capture."
# Chrome's own notice for an extension that came from a file. Seen on Chrome for Windows.
CRX_WARNING = "Chrome marks an extension installed from a file as not listed in the Chrome Web Store and may turn it off."
MANIFEST_NAME = "manifest.json"
STABLE_SUBDIR = Path("HivePlanner") / "browser-extension"


class BrowserExtError(Exception):
    """Bundled extension missing, install target invalid, or browser set-up failed."""


class InstallGuide(NamedTuple):
    """What to tell the user once Hive's part of an install is done.

    ``done`` says what Hive just did. ``steps`` are what the user does next, in order, one
    action each. ``notes`` are conditions and warnings; they are not steps and are not numbered.
    """

    done: str
    steps: tuple[str, ...]
    notes: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        """The guide as plain lines with numbered steps, for a terminal."""
        return [self.done, *(f"{n}. {step}" for n, step in enumerate(self.steps, 1)), *self.notes]


class Browser(NamedTuple):
    name: str
    exes: tuple[str, ...]
    # Windows locations, relative to Program Files or %LOCALAPPDATA%.
    win_paths: tuple[str, ...]
    # None means unsupported (Firefox needs its own port of this extension).
    page: str | None
    # Generic exe names (launcher.exe) are not matched on PATH, since an unrelated
    # program could share the name. Only the registry and known folders are used.
    path_lookup: bool = True


BROWSERS: dict[str, Browser] = {
    "chrome": Browser("Google Chrome", ("chrome.exe",), (r"Google\Chrome\Application\chrome.exe",), "chrome://extensions"),
    "edge": Browser("Microsoft Edge", ("msedge.exe",), (r"Microsoft\Edge\Application\msedge.exe",), "edge://extensions"),
    "brave": Browser("Brave", ("brave.exe",), (r"BraveSoftware\Brave-Browser\Application\brave.exe",), "brave://extensions"),
    "opera": Browser("Opera", ("opera.exe", "launcher.exe"), (r"Programs\Opera\launcher.exe", r"Opera\launcher.exe"),
                     "opera://extensions", path_lookup=False),
    "vivaldi": Browser("Vivaldi", ("vivaldi.exe",), (r"Vivaldi\Application\vivaldi.exe",), "vivaldi://extensions"),
    "firefox": Browser("Firefox", ("firefox.exe",), (r"Mozilla Firefox\firefox.exe",), None),
}


# --- bundled extension ------------------------------------------------------

def bundled_extension_dir() -> Path:
    """Return the unpacked extension shipped inside hive_planner."""
    path = Path(__file__).resolve().parent / "browser_extension" / EXTENSION_DIR_NAME
    if not (path / MANIFEST_NAME).is_file():
        raise BrowserExtError(f"Bundled extension missing manifest: {path}")
    return path


def read_manifest(ext_dir: Path | None = None) -> dict:
    return json.loads(((ext_dir or bundled_extension_dir()) / MANIFEST_NAME).read_text(encoding="utf-8"))


def package_extension(out_zip: Path, ext_dir: Path | None = None) -> Path:
    """Write the extension as a zip with manifest.json at the archive root."""
    root = (ext_dir or bundled_extension_dir()).resolve()
    out_zip = Path(out_zip).resolve()
    if out_zip.is_relative_to(root):
        raise BrowserExtError("Write the zip outside the extension folder.")
    files = sorted(p for p in root.rglob("*") if p.is_file())  # before the zip exists
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            zf.write(file_path, file_path.relative_to(root).as_posix())
    return out_zip


def pack_extension_as_crx(
    dest_folder: Path,
    ext_dir: Path | None = None,
    detected: dict[str, Path | None] | None = None,
) -> tuple[Path, InstallGuide]:
    """Pack the extension as a signed .crx file in ``dest_folder``.

    Uses a Chromium browser's own ``--pack-extension`` command-line switch: a one-shot
    build action that reads a folder and writes a .crx next to it, then exits. It does not
    open the browser's UI or touch the user's real profile (it runs against a throwaway
    profile directory made for this call only).

    The result is a file meant to be dragged onto that browser's own extensions page, with
    Developer mode on; the browser's own drop handling and "Add extension" confirmation
    finish the install. Some Chrome channels refuse a .crx that is not from the Chrome Web
    Store ("not added by the Chrome Web Store" / disabled on restart); when that happens,
    unpacked install (``set_up_for_browser``) is the reliable fallback.

    A signing key is kept at ``<dest>/HivePlanner/browser-extension/hive-chat-capture.pem``
    (generated on first use) so a later re-pack, e.g. after an update, keeps the same
    extension id instead of installing as a second, separate copy.
    """
    root = (ext_dir or bundled_extension_dir()).resolve()
    browsers = detected if detected is not None else detect_browsers()
    exe = None
    for key in ("chrome", "edge", "brave", "opera", "vivaldi"):
        candidate = browsers.get(key)
        if candidate:
            exe = candidate
            break
    if exe is None:
        raise BrowserExtError("No installed Chromium browser was found to pack the extension.")

    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    key_path = Path(base) / STABLE_SUBDIR / f"{EXTENSION_DIR_NAME}.pem"
    key_path.parent.mkdir(parents=True, exist_ok=True)

    dest_folder = Path(dest_folder).resolve()
    dest_folder.mkdir(parents=True, exist_ok=True)

    version = read_manifest(root).get("version", "0")
    staging = Path(tempfile.mkdtemp(prefix="hive-crx-"))
    try:
        source = staging / EXTENSION_DIR_NAME
        shutil.copytree(root, source)
        from hive_planner.chat_capture import write_extension_config

        write_extension_config(source)

        pack_args = [
            str(exe),
            f"--user-data-dir={staging / 'profile'}",
            "--no-first-run",
            "--no-default-browser-check",
            f"--pack-extension={source}",
            "--no-message-box",
        ]
        if key_path.is_file():
            pack_args.append(f"--pack-extension-key={key_path}")
        try:
            result = subprocess.run(pack_args, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BrowserExtError(f"Could not run the browser's packer: {exc}") from exc

        crx_out = source.with_suffix(".crx")
        pem_out = source.with_suffix(".pem")
        if not crx_out.is_file():
            detail = (result.stderr or result.stdout or "no output").strip() or f"exit code {result.returncode}"
            raise BrowserExtError(f"Packing the extension failed: {detail}")
        if not key_path.is_file() and pem_out.is_file():
            shutil.move(str(pem_out), str(key_path))  # kept, so a later re-pack has the same id

        dest_crx = dest_folder / f"hive-chat-capture-v{version}.crx"
        shutil.copy2(crx_out, dest_crx)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    guide = InstallGuide(
        done=f"Saved {dest_crx.name} in {dest_crx.parent}.",
        steps=(
            "In your browser's address bar, type the extensions address (chrome://extensions, edge://extensions) and press Enter.",
            "Turn on Developer mode. It is a switch on that page.",
            "Drag the file onto the page. If the browser asks, click Add extension.",
        ),
        notes=(f"{CRX_WARNING} If that happens, remove it and use Install instead.", KEEP_OPEN_NOTE),
    )
    return dest_crx, guide


def _manifest_name(folder: Path) -> str | None:
    try:
        data = json.loads((folder / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("name") if isinstance(data, dict) else None


def install_extension(target: Path, ext_dir: Path | None = None) -> Path:
    """Copy the unpacked extension to ``target``, ready for "Load unpacked".

    An earlier copy is replaced only when it is readable and is this extension.
    The copy is staged first, so a failed copy never destroys a working one.
    """
    staging: Path | None = None
    try:
        root = (ext_dir or bundled_extension_dir()).resolve()
        dest = Path(target).resolve()
        if dest == root or root in dest.parents or dest in root.parents:
            raise BrowserExtError("Install target must not overlap the bundled source folder.")
        if dest.exists():
            if not dest.is_dir():
                raise BrowserExtError(f"Install target is a file: {dest}")
            if _manifest_name(dest) != read_manifest(root).get("name"):
                raise BrowserExtError(
                    f"Refusing to overwrite {dest}: it is not a readable copy of this extension. "
                    "Delete that folder by hand, then try again."
                )
        staging = dest.with_name(dest.name + ".installing")
        backup = dest.with_name(dest.name + ".previous")
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(root, staging)
        # Pair the copy with this Hive install (port and token), so the user types nothing.
        from hive_planner.chat_capture import write_extension_config

        write_extension_config(staging)
        # Move the old copy aside by renaming it, not by deleting it: Windows refuses a rename of a
        # folder that is in use, and a delete that fails part-way would leave the old copy broken.
        shutil.rmtree(backup, ignore_errors=True)
        had_old = dest.exists()
        if had_old:
            dest.rename(backup)
        try:
            staging.rename(dest)
        except OSError:
            if had_old:
                try:
                    backup.rename(dest)  # put the working copy back
                except OSError as restore_exc:
                    raise OSError(f"{restore_exc}; the working copy is kept at {backup}") from restore_exc
            raise
        if had_old:
            shutil.rmtree(backup, ignore_errors=True)
        return dest
    except (OSError, ValueError) as exc:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        raise BrowserExtError(f"Could not install to {target}: {exc}") from exc


# --- browser detection and set-up ------------------------------------------

def _registry_exe(exe_name: str) -> Path | None:
    """Look up an executable in the Windows App Paths registry keys."""
    if sys.platform != "win32":
        return None
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value = winreg.QueryValueEx(key, "")[0]
        except OSError:
            continue
        if checked := _checked_registered_path(exe_name, value):
            return checked
    return None


def _checked_registered_path(exe_name: str, value: object) -> Path | None:
    """Accept a registry value only if it names the exe we asked for and the file exists.

    HKCU is writable by any program the user runs, so the value is not trusted as-is.
    """
    if not value:
        return None
    path = Path(str(value).strip('"'))
    return path if path.name.lower() == exe_name.lower() and path.is_file() else None


def find_browser_exe(browser: Browser) -> Path | None:
    for exe_name in browser.exes:
        if registered := _registry_exe(exe_name):
            return registered
        if browser.path_lookup and (on_path := shutil.which(exe_name)):
            return Path(on_path)
    roots = [os.environ.get(v) for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for root in filter(None, roots):
        for rel in browser.win_paths:
            if (Path(root) / rel).is_file():
                return Path(root) / rel
    return None


def detect_browsers() -> dict[str, Path | None]:
    """Map each browser key to its executable, or None when it is not installed."""
    return {key: find_browser_exe(browser) for key, browser in BROWSERS.items()}


def set_up_for_browser(key: str, detected: dict[str, Path | None] | None = None) -> tuple[Path, InstallGuide]:
    """Copy and pair the extension, then start the browser.

    Returns the extension folder and the guide the user should see. Browsers cannot be
    made to load the extension silently, so the steps in the guide stay with the user.
    """
    browser = BROWSERS.get(key)
    if browser is None:
        raise BrowserExtError(f"Unknown browser: {key}")
    if browser.page is None:
        raise BrowserExtError(f"{browser.name} is not supported yet: it needs its own port of this extension.")
    exe = (detected if detected is not None else detect_browsers()).get(key)
    if exe is None:
        raise BrowserExtError(f"{browser.name} was not found on this computer.")

    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    folder = install_extension(Path(base) / STABLE_SUBDIR / EXTENSION_DIR_NAME)
    try:
        subprocess.Popen([str(exe), browser.page])
    except OSError as exc:
        raise BrowserExtError(f"Could not start {browser.name}: {exc}") from exc
    # Chrome, Edge and Opera replace a chrome:// style address given on their command line with a
    # new-tab page (checked on current versions), so the user enters it. Only the browser starts here.
    # No File Explorer window is opened: it would cover the browser the user needs next, and the
    # folder is chosen by pasting its path into the browser's own folder window.
    guide = InstallGuide(
        done=(
            f"Extension v{read_manifest(folder).get('version')} is on this computer and paired with this Hive. "
            f"{browser.name} is starting."
        ),
        steps=(
            f"In {browser.name}'s address bar, type or paste {browser.page} and press Enter.",
            "Turn on Developer mode. It is a switch on that page.",
            "Copy the folder path shown below.",
            "Click Load unpacked. Paste the path into the folder window and click Select Folder.",
        ),
        notes=(
            "Loaded it before? Click Reload on its card instead.",
            KEEP_OPEN_NOTE,
        ),
    )
    return folder, guide

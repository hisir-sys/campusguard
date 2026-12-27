# Copyright (c) 2026 Retra. All rights reserved. Proprietary and confidential; see LICENSE.
"""Self-update for the installed Windows build.

The release workflow publishes ``Retra-Setup.exe`` (an Inno Setup
installer) plus ``checksum.txt`` to the rolling ``latest`` GitHub release.
The app checks in the background after sign-in, downloads the installer,
verifies its SHA-256, and — only if the user agrees — runs it silently. The
installer closes Retra, replaces the files and relaunches it.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

from campusguard.build_info import BUILD_VERSION, GITHUB_REPOSITORY, RELEASE_TAG

INSTALLER_ASSET = "Retra-Setup.exe"
# Releases also carry the installer under its old name so apps installed before the rename can still update.
LEGACY_INSTALLER_ASSET = "CampusGuard-Setup.exe"
CHECKSUM_ASSET = "checksum.txt"
_API_URL = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/tags/{RELEASE_TAG}"
_USER_AGENT = "Retra-Updater/2.0"
_MIN_INSTALLER_BYTES = 1_000_000


def _log(message: str) -> None:
    """Append one line to updater.log in the app-data folder (never raises)."""
    try:
        import time

        from campusguard.storage import application_data_dir

        folder = application_data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        log_path = folder / "updater.log"
        if log_path.exists() and log_path.stat().st_size > 200_000:
            log_path.write_text("", encoding="utf-8")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


def _request(url: str, timeout: float = 10.0):
    return urlopen(
        Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT}),
        timeout=timeout,
    )


def _version_number(value: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def select_update(release: dict, current_version: str) -> dict | None:
    """Pure helper: pick the installer/checksum assets if the release is newer."""
    remote_version = str(release.get("body", "")).strip()
    if not remote_version:
        remote_version = str(release.get("tag_name", "")).removeprefix("v")
    if _version_number(remote_version) <= _version_number(current_version):
        return None
    installer_url = None
    checksum_url = None
    for asset in release.get("assets", []):
        if asset.get("name") == INSTALLER_ASSET or (asset.get("name") == LEGACY_INSTALLER_ASSET and not installer_url):
            installer_url = asset.get("browser_download_url")
        elif asset.get("name") == CHECKSUM_ASSET:
            checksum_url = asset.get("browser_download_url")
    if not installer_url or not checksum_url:
        return None
    return {"version": remote_version, "url": installer_url, "checksum_url": checksum_url}


def check_for_update_detailed() -> tuple[dict | None, str]:
    """Return (update-or-None, plain-language result) for the UI and the log."""
    if BUILD_VERSION == "dev" or not getattr(sys, "frozen", False):
        message = "Update checks only run in the installed Retra app."
        _log(f"update check skipped (version={BUILD_VERSION!r}, frozen={getattr(sys, 'frozen', False)})")
        return None, message
    try:
        with _request(_API_URL) as response:
            release = json.loads(response.read().decode("utf-8"))
    except Exception as error:
        _log(f"update check failed: {type(error).__name__}: {error}")
        return None, "Could not reach the update server. Check the internet connection."
    update = select_update(release, BUILD_VERSION)
    latest = str(release.get("body", "")).strip()
    _log(f"installed={BUILD_VERSION} latest={latest!r} update={'yes' if update else 'no'}")
    if update:
        return update, f"Build {update['version']} is available (you have build {BUILD_VERSION})."
    return None, f"You are up to date (build {BUILD_VERSION})."


def check_for_update() -> dict | None:
    return check_for_update_detailed()[0]


def _marker_path() -> Path:
    from campusguard.storage import application_data_dir

    return application_data_dir() / "pending_update.json"


def mark_update_started(new_version: str) -> None:
    """Remember that an update was launched, so the next start can confirm it."""
    try:
        path = _marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"from": BUILD_VERSION, "to": str(new_version)}), encoding="utf-8")
    except Exception as error:
        _log(f"could not write update marker: {error}")


def consume_update_marker() -> dict | None:
    """Return {"from","to"} once, after the app restarted on the new build."""
    try:
        path = _marker_path()
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink(missing_ok=True)
        if _version_number(BUILD_VERSION) >= _version_number(str(data.get("to"))) >= 0:
            _log(f"update confirmed: {data.get('from')} -> {BUILD_VERSION}")
            return data
        _log(f"update marker ignored (installed={BUILD_VERSION}, expected={data.get('to')})")
    except Exception as error:
        _log(f"could not read update marker: {error}")
    return None


def _archive_dir() -> Path:
    from campusguard.storage import application_data_dir

    return application_data_dir() / "installers"


def archive_installer(installer: Path, version: str) -> None:
    """Keep the last few verified installers so a bad update can be rolled back."""
    try:
        folder = _archive_dir()
        folder.mkdir(parents=True, exist_ok=True)
        number = _version_number(str(version))
        if number < 0:
            return
        shutil.copy2(installer, folder / f"Retra-Setup-{number}.exe")
        kept = sorted(folder.glob("Retra-Setup-*.exe"), key=lambda p: _version_number(p.stem.rsplit("-", 1)[-1]))
        for old in kept[:-3]:
            old.unlink(missing_ok=True)
        _log(f"installer for build {number} archived")
    except Exception as error:
        _log(f"could not archive installer: {error}")


def rollback_candidate() -> tuple[int, Path] | None:
    """Newest archived installer that is older than the running build."""
    try:
        current = _version_number(BUILD_VERSION)
        best: tuple[int, Path] | None = None
        for path in _archive_dir().glob("Retra-Setup-*.exe"):
            number = _version_number(path.stem.rsplit("-", 1)[-1])
            if 0 <= number < current and path.stat().st_size >= _MIN_INSTALLER_BYTES:
                if best is None or number > best[0]:
                    best = (number, path)
        return best
    except Exception:
        return None


def launch_rollback() -> int | None:
    """Reinstall the previous build. The caller must quit the app when this returns a build number."""
    candidate = rollback_candidate()
    if candidate is None:
        return None
    number, path = candidate
    _log(f"rolling back from {BUILD_VERSION} to {number}")
    mark_update_started(str(number))
    if not launch_installer(path):
        consume_update_marker()
        return None
    return number


def failed_update_marker() -> dict | None:
    """If the last update never took effect, return its marker (once) so the UI can say so."""
    try:
        path = _marker_path()
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if _version_number(BUILD_VERSION) < _version_number(str(data.get("to"))):
            path.unlink(missing_ok=True)
            _log(f"update to {data.get('to')} did not take effect (still {BUILD_VERSION})")
            return data
    except Exception:
        pass
    return None


def download_installer(url: str, checksum_url: str) -> Path | None:
    """Download and verify the installer. Returns its path, or None on any failure."""
    try:
        with _request(checksum_url) as response:
            checksum_text = response.read().decode("utf-8").strip()
        expected = checksum_text.split()[0].lower()
        if len(expected) != 64:
            _log("download aborted: checksum.txt is not a SHA-256 value")
            return None
        folder = Path(tempfile.gettempdir()) / "RetraUpdate"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / INSTALLER_ASSET
        with _request(url, timeout=120) as response, target.open("wb") as output:
            shutil.copyfileobj(response, output, length=1024 * 1024)
        if target.stat().st_size < _MIN_INSTALLER_BYTES:
            target.unlink(missing_ok=True)
            return None
        digest = hashlib.sha256()
        with target.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != expected:
            target.unlink(missing_ok=True)
            _log("download rejected: SHA-256 mismatch")
            return None
        _log("installer downloaded and verified")
        return target
    except Exception as error:
        _log(f"download failed: {type(error).__name__}: {error}")
        return None


def launch_installer(installer: Path) -> bool:
    """Start the silent installer. The caller must quit the app right afterwards."""
    try:
        subprocess.Popen(
            [str(installer), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
            close_fds=True,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        return True
    except Exception:
        return False


def prepare_update() -> tuple[dict, Path] | None:
    """Check for a newer release and download + verify its installer (blocking)."""
    latest = check_for_update()
    if not latest:
        return None
    installer = download_installer(latest["url"], latest["checksum_url"])
    if not installer:
        return None
    return latest, installer

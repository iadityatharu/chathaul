"""Thin wrapper around the `adb` binary.

We deliberately shell out rather than speak the ADB protocol ourselves: the official
platform-tools are free, tiny, and handle every quirk of USB/OEM drivers.

No root is needed. Since Android 11 the *only* WhatsApp folder we need is
`/sdcard/Android/media/com.whatsapp/WhatsApp/`, which stays readable by the `shell`
user (scoped storage restricts apps, not ADB).
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

WA_MEDIA_ROOT = "/sdcard/Android/media/com.whatsapp/WhatsApp"
WA_MEDIA_ROOT_ALTS = (
    "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp",
    "/sdcard/WhatsApp",                       # very old installs (pre-2021)
)
WA_BUSINESS_MEDIA_ROOT = "/sdcard/Android/media/com.whatsapp.w4b/WhatsApp Business"
WA_BUSINESS_MEDIA_ROOT_ALTS = (
    "/storage/emulated/0/Android/media/com.whatsapp.w4b/WhatsApp Business",
    "/sdcard/WhatsApp Business",
)

# A complete database. `msgstore-increment-…` files only hold changes and cannot be opened on their own.
FULL_BACKUP = re.compile(r"msgstore(-\d{4}-\d{2}-\d{2}\.\d+)?\.db\.crypt15")

# Sub-folders of WhatsApp/Media we migrate. Order = priority when disk space is limited.
MEDIA_DIRS = [
    "WhatsApp Images",
    "WhatsApp Video",
    "WhatsApp Voice Notes",
    "WhatsApp Audio",
    "WhatsApp Documents",
    "WhatsApp Animated Gifs",
    "WhatsApp Stickers",
    "WhatsApp Video Notes",
]


def media_dirs(business: bool = False) -> list[str]:
    """Business names every folder `WhatsApp Business Images` etc. (seen on a Galaxy S23, 2026-12-15)."""
    return [d.replace("WhatsApp ", "WhatsApp Business ", 1) for d in MEDIA_DIRS] if business else list(MEDIA_DIRS)


class AdbError(Exception):
    pass


@dataclass
class Device:
    serial: str
    state: str
    model: str | None = None


EXTRA_DIRS: list[str] = []      # searched before the copy that comes with the desktop app


def _bundled_dirs() -> list[str]:
    """Where the desktop app's own adb is, seen from the frozen engine (one place per system)."""
    if not getattr(sys, "frozen", False):
        return []
    here = os.path.dirname(os.path.realpath(sys.executable))
    places = {"win32": ".", "darwin": "../Resources"}
    return [os.path.normpath(os.path.join(here, places.get(sys.platform, "../lib/ChatHaul"), "platform-tools"))]


@functools.lru_cache(maxsize=8)
def _signed_by_google(path: str) -> bool:
    """macOS only: adb gets access to the whole phone, so a swapped binary must not run."""
    r = subprocess.run(["/usr/bin/codesign", "--verify", "--strict",
                        '-R=anchor apple generic and certificate leaf[subject.OU] = "EQHXZ8M8AV"', path],
                       capture_output=True)
    return r.returncode == 0


def find_adb() -> str:
    path = _locate_adb()
    if sys.platform == "darwin" and not _signed_by_google(os.path.realpath(path)):
        raise AdbError(f"{path} is not signed by Google, so it was not used. Install Android platform-tools from "
                       "https://developer.android.com/tools/releases/platform-tools.")
    return path


def _locate_adb() -> str:
    exe_name = "adb.exe" if os.name == "nt" else "adb"
    for d in [*EXTRA_DIRS, *_bundled_dirs()]:
        c = os.path.join(d, exe_name)
        if os.path.isfile(c):
            return c
    exe = shutil.which("adb")
    if exe:
        return exe
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
        "/opt/homebrew/bin/adb",
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    raise AdbError(
        "adb not found. Install Android platform-tools "
        "(https://developer.android.com/tools/releases/platform-tools) and add it to PATH."
    )


_started_server = False


def _server_running() -> bool:
    try:
        port = int(os.environ.get("ANDROID_ADB_SERVER_PORT", "5037"))
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except (OSError, ValueError, OverflowError):
        return False


def stop_own_server() -> None:
    """adb leaves a helper running that would keep the app's files in use (Windows then cannot update or remove the
    app). Only stopped if it was not running before us, so Android Studio and others keep theirs."""
    global _started_server
    if _started_server:
        _started_server = False
        with contextlib.suppress(AdbError, OSError, subprocess.SubprocessError):
            subprocess.run([find_adb(), "kill-server"], capture_output=True, timeout=5)


def run(args: list[str], *, check: bool = True, serial: str | None = None, timeout: int | None = None) -> str:
    cmd = [find_adb()]
    if serial:
        cmd += ["-s", serial]
    cmd += args
    global _started_server
    _started_server = _started_server or not _server_running()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
    if check and r.returncode != 0:
        raise AdbError(f"adb {' '.join(args)} failed ({r.returncode}): {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def devices() -> list[Device]:
    out = run(["devices", "-l"])
    result = []
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        serial, state = parts[0], parts[1]
        model = None
        m = re.search(r"model:(\S+)", line)
        if m:
            model = m.group(1)
        result.append(Device(serial, state, model))
    return result


def require_device(serial: str | None = None) -> Device:
    devs = devices()
    if not devs:
        raise AdbError(
            "No Android device found. Enable Developer options > USB debugging, plug in via USB, "
            "and accept the 'Allow USB debugging?' prompt on the phone."
        )
    if serial:
        for d in devs:
            if d.serial == serial:
                if d.state != "device":
                    raise AdbError(f"Device {serial} is '{d.state}' (unauthorized? check the phone screen)")
                return d
        raise AdbError(f"Device {serial} not connected")
    ready = [d for d in devs if d.state == "device"]
    if not ready:
        raise AdbError(f"Device found but state is '{devs[0].state}'. Accept the USB debugging prompt on the phone.")
    if len(ready) > 1:
        raise AdbError("Several devices connected; pass --serial " + " or ".join(d.serial for d in ready))
    return ready[0]


def shell(cmd: str, serial: str | None = None, check: bool = True) -> str:
    return run(["shell", cmd], serial=serial, check=check)


def detect_wa_root(serial: str | None = None, business: bool = False) -> str:
    """The WhatsApp folder on the phone. Where several exist (an old one is often left behind by an Android
    update), the one with a backup we can open wins. A second copy of the app is only used if the main one is absent."""
    roots = [WA_BUSINESS_MEDIA_ROOT, *WA_BUSINESS_MEDIA_ROOT_ALTS] if business else [WA_MEDIA_ROOT, *WA_MEDIA_ROOT_ALTS]
    for group in (lambda: roots, lambda: _second_app_roots(serial, business)):
        found = []
        for root in group():
            names = shell(f"ls {shlex.quote(root + '/Databases')} 2>/dev/null", serial=serial, check=False).split()
            if any(FULL_BACKUP.fullmatch(n) for n in names):
                return root
            if any("msgstore" in n for n in names):
                found.append(root)
        if found:
            return found[0]
    raise AdbError(
        "Could not find WhatsApp/Databases on the phone. Open WhatsApp > Settings > Chats > "
        "Chat backup and tap BACK UP, then retry."
    )


def _second_app_roots(serial: str | None, business: bool) -> list[str]:
    """Samsung Dual Messenger, Xiaomi Dual apps, work profiles and the like run WhatsApp as another Android user,
    whose storage is /storage/emulated/<user>. Many phones do not let adb read it. Unverified on real phones."""
    tail = (WA_BUSINESS_MEDIA_ROOT if business else WA_MEDIA_ROOT).removeprefix("/sdcard")
    users = shell("ls /storage/emulated 2>/dev/null", serial=serial, check=False).split()
    return [f"/storage/emulated/{u}{tail}" for u in users if re.fullmatch(r"[1-9]\d{0,3}", u)]


def list_backups(root: str, serial: str | None = None) -> list[str]:
    folder = shlex.quote(root + "/Databases")
    out = shell(f"ls -1 {folder} 2>/dev/null || ls {folder}", serial=serial)      # old Androids have no `ls -1`
    return [line.strip() for line in out.splitlines() if line.strip().startswith("msgstore")]


def dir_size_bytes(path: str, serial: str | None = None) -> int | None:
    out = shell(f"du -sk {shlex.quote(path)} 2>/dev/null", serial=serial, check=False)
    m = re.match(r"(\d+)", out.strip())
    return int(m.group(1)) * 1024 if m else None


def pull(remote: str, local: str, serial: str | None = None, progress: Callable[[str], None] | None = None) -> None:
    os.makedirs(local, exist_ok=True)
    cmd = [find_adb()]
    if serial:
        cmd += ["-s", serial]
    cmd += ["pull", "-a", remote, local]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    assert proc.stdout
    last = ""
    for line in proc.stdout:
        last = line.rstrip()
        if progress and last:
            progress(last)
    proc.wait()
    if proc.returncode != 0:
        raise AdbError(f"adb pull {remote} failed: {last}")


NO_CRYPT15_MSG = (
    "No .crypt15 backup on the phone. Turn on WhatsApp > Settings > Chats > Chat backup > "
    "End-to-end encrypted backup (choose the 64-digit key), then tap BACK UP and retry."
)


def has_crypt15(root: str, serial: str | None = None) -> bool:
    return newest_backup(root, serial) is not None


def newest_backup(root: str, serial: str | None = None) -> str | None:
    """msgstore.db.crypt15 is the current one; some phones only have dated copies."""
    full = [b for b in list_backups(root, serial) if FULL_BACKUP.fullmatch(b)]
    return "msgstore.db.crypt15" if "msgstore.db.crypt15" in full else max(full, default=None)


def pull_databases(dest: str, root: str, *, serial: str | None = None,
                   progress: Callable[[str], None] | None = None) -> str:
    """Pull only the newest complete backup."""
    name = newest_backup(root, serial)
    if name is None:
        raise AdbError(NO_CRYPT15_MSG)
    local = os.path.join(dest, "Databases")
    os.makedirs(local, exist_ok=True)
    pull(f"{root}/Databases/{name}", local, serial, progress)
    for old in os.listdir(local):           # our own copies from an earlier run, which would otherwise be preferred
        if old != name and FULL_BACKUP.fullmatch(old):
            os.remove(os.path.join(local, old))
    return local


def local_tree_bytes(path: str) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def pull_media(dest: str, root: str, *, serial: str | None = None,
               progress: Callable[[str], None] | None = None,
               percent: Callable[[float], None] | None = None) -> list[str]:
    """Pull every media folder. `percent` (0..100) is derived from bytes landed locally versus
    the remote folder size, because `adb pull` prints no progress when its output is a pipe."""
    import threading

    media_local = os.path.join(dest, "Media")
    os.makedirs(media_local, exist_ok=True)
    total_remote = dir_size_bytes(f"{root}/Media", serial) if percent else None
    stop = threading.Event()

    def poll() -> None:
        while not stop.wait(1.0):
            if total_remote:
                pct = min(99.0, 100.0 * local_tree_bytes(media_local) / total_remote)
                percent(pct)  # type: ignore[misc]

    t = threading.Thread(target=poll, daemon=True) if percent else None
    if t:
        t.start()
    pulled = []
    try:
        for d in media_dirs(business=root.endswith("/WhatsApp Business")):
            remote = f"{root}/Media/{d}"
            exists = shell(f"[ -d {shlex.quote(remote)} ] && echo yes", serial=serial, check=False).strip()
            if exists != "yes":
                continue
            pull(remote, media_local, serial, progress)
            pulled.append(d)
    finally:
        stop.set()
        if t:
            t.join(timeout=2)
    if percent:
        percent(100.0)
    return pulled


def pull_whatsapp(dest: str, *, serial: str | None = None, include_media: bool = True,
                  business: bool = False, progress: Callable[[str], None] | None = None) -> dict:
    """Pull Databases/ (always) and Media/<dirs> (optional) into `dest`.

    Returns a summary dict with local paths."""
    root = detect_wa_root(serial, business)
    os.makedirs(dest, exist_ok=True)
    summary = {
        "root": root,
        "databases_dir": pull_databases(dest, root, serial=serial, progress=progress),
        "media_dir": None,
        "media_pulled": [],
    }
    if include_media:
        summary["media_pulled"] = pull_media(dest, root, serial=serial, progress=progress)
        summary["media_dir"] = os.path.join(dest, "Media")
    return summary


def export_contacts(serial: str | None = None) -> dict[str, str]:
    """Best-effort phone-number -> name map using the Contacts content provider.

    Works on most devices from the ADB shell without root. Returns {} if denied."""
    out = shell(
        "content query --uri content://com.android.contacts/data/phones "
        "--projection display_name:data1",
        serial=serial,
        check=False,
    )
    result: dict[str, str] = {}
    for line in out.splitlines():
        m = re.search(r"display_name=(.*?), data1=(.*)$", line)
        if not m:
            continue
        name, number = m.group(1).strip(), m.group(2).strip()
        digits = re.sub(r"\D", "", number)
        if name and name != "NULL" and digits:
            result[digits] = name
    return result

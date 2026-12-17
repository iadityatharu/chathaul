"""Talk to the iPhone through pymobiledevice3 (pure Python; Windows needs Apple's
"Apple Mobile Device Support"/iTunes drivers, Linux needs `usbmuxd`, macOS needs nothing).

pymobiledevice3 >= 5 is asyncio-based and a LockdownClient is bound to the event loop that
created it, so every public function here runs ONE coroutine (connect → service → action)
on ONE loop. Older sync releases are handled by `_aw`, which awaits only when needed.

There is no second route: if a call fails, nothing is repeated behind the user's back. An automatic
retry could start another restore on a phone that is already half-way through one.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass

Progress = Callable[[float], None]


class DeviceError(Exception):
    pass


# What answers for a plugged-in iPhone is part of macOS, but has to be installed elsewhere.
NO_DRIVER = {
    "win32": "Apple's iPhone driver is not running. Install \"Apple Devices\" from the Microsoft Store, open it once, "
             "then plug the iPhone in again.",
    "darwin": "macOS is not answering for USB devices. Restart the Mac and try again.",
    "linux": "the iPhone driver is not running. Install usbmuxd, then plug the iPhone in again.",
}


# Every part of pymobiledevice3 this file uses. They are loaded on first use, so a part missing from the packaged app
# would otherwise only show once a phone is plugged in.
PARTS = (
    "pymobiledevice3",
    "pymobiledevice3.lockdown",
    "pymobiledevice3.services.mobilebackup2", "pymobiledevice3.services.diagnostics",
    "pymobiledevice3.usbmux",
)


def load_everything() -> None:
    import importlib

    for name in PARTS:
        importlib.import_module(name)


def driver_ready() -> bool:
    """Is there something on this computer that talks to iPhones? Without it no iPhone can ever show up."""
    if sys.platform == "darwin":
        return True
    try:
        if sys.platform == "win32":
            with socket.create_connection(("127.0.0.1", 27015), timeout=0.5):       # Apple's own service
                return True
        return os.path.exists("/var/run/usbmuxd")
    except OSError:
        return False


def _pmd3_available() -> bool:
    try:
        import pymobiledevice3  # noqa: F401
        return True
    except ImportError:
        return False


def _require() -> None:
    if not _pmd3_available():
        raise DeviceError(
            "pymobiledevice3 is not installed. Run start.sh (or start.bat) in the ChatHaul folder again. "
            "(Windows: also install iTunes / Apple Mobile Device Support; Linux: apt install usbmuxd)."
        )


@dataclass
class IDevice:
    udid: str
    name: str
    ios_version: str
    will_encrypt: bool
    disk_capacity: int | None = None    # bytes of user data partition
    disk_available: int | None = None   # bytes free on the iPhone

    @property
    def disk_used(self) -> int | None:
        if self.disk_capacity is None or self.disk_available is None:
            return None
        return max(0, self.disk_capacity - self.disk_available)


async def _aw(value):
    """Await if awaitable (async pymobiledevice3), else return as-is (old sync releases)."""
    return await value if inspect.isawaitable(value) else value


def _run(coro):
    """Run one coroutine to completion on a fresh loop, translating pymobiledevice3 errors."""
    _require()
    from pymobiledevice3 import exceptions as ex  # type: ignore

    try:
        return asyncio.run(coro)
    except ex.ConnectionTerminatedError as e:
        raise DeviceError("The iPhone dropped the connection (locked? passcode prompt?). Unlock it; retrying.") from e
    except ex.NoDeviceConnectedError as e:
        raise DeviceError("No iPhone found over USB. Unlock it, plug it in, and tap 'Trust'.") from e
    except getattr(ex, "ConnectionFailedToUsbmuxdError", ()) as e:
        raise DeviceError(f"No iPhone found over USB: {NO_DRIVER.get(sys.platform, NO_DRIVER['linux'])}") from e
    except getattr(ex, "PairingError", ()) as e:
        raise DeviceError(f"Pairing failed: {e}. Unlock the iPhone and tap 'Trust this computer'.") from e
    except getattr(ex, "PasswordRequiredError", ()) as e:
        raise DeviceError("The iPhone is locked. Unlock it and try again.") from e
    except getattr(ex, "UserDeniedPairingError", ()) as e:
        raise DeviceError("You tapped 'Don't Trust' on the iPhone. Unplug, replug, and tap Trust.") from e


async def _connect(udid: str | None):
    from pymobiledevice3.lockdown import create_using_usbmux  # type: ignore

    return await _aw(create_using_usbmux(serial=udid or await _find_iphone()))


async def _device_class(serial: str) -> str:
    """"iPhone", "iPad" …, read without pairing, so no Trust question appears on a device we will not use.
    "" if it does not say."""
    from pymobiledevice3.lockdown import create_using_usbmux  # type: ignore

    lockdown = None
    try:
        lockdown = await _aw(create_using_usbmux(serial=serial, autopair=False))
        return str(await _aw(lockdown.get_value(key="DeviceClass")) or "")
    except Exception:  # noqa: BLE001 — then the real connection, which follows, gives the proper explanation
        return ""
    finally:
        if lockdown is not None:
            await _close(lockdown)


async def _find_iphone() -> str:
    """The one iPhone on a cable. Never a guess between two, and never one that is only reachable over Wi-Fi."""
    from pymobiledevice3.usbmux import list_devices  # type: ignore

    serials = list(dict.fromkeys(d.serial for d in await _aw(list_devices()) if d.is_usb))
    iphones = [s for s in serials if await _device_class(s) in ("iPhone", "")]
    if not serials:
        raise DeviceError("No iPhone found over USB. Unlock it, plug it in, and tap 'Trust'.")
    if not iphones:
        raise DeviceError("No iPhone found over USB, only another Apple device. Plug in the iPhone.")
    if len(iphones) > 1:
        raise DeviceError("Several iPhones are connected. Unplug all but the one that should get the chats.")
    return iphones[0]


async def _close(lockdown) -> None:
    close = getattr(lockdown, "close", None)
    if close:
        try:
            await _aw(close())
        except Exception:  # noqa: BLE001
            pass


async def _service(lockdown):
    from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service  # type: ignore

    last: Exception | None = None
    for attempt in range(2):
        svc = Mobilebackup2Service(lockdown)
        # some releases require an explicit async connect step
        connect = getattr(svc, "connect", None)
        if not (connect and inspect.iscoroutinefunction(connect)):
            return svc
        try:
            await connect()
            return svc
        except Exception as e:  # noqa: BLE001 — pymobiledevice3's own hierarchy (ConnectionTerminatedError, …)
            last = e
            if attempt == 0:
                # Verified on iPhone 13 / iOS 27.2 (2026-09-23): the FIRST connect to the backup service fails
                # with "SSL handshake is taking longer than 10 seconds" (pymobiledevice3's limit) and the
                # retry 1.5 s later succeeds; the 41 GB backup then ran to completion.
                await asyncio.sleep(1.5)
    assert last is not None
    raise last


async def _will_encrypt(svc, lockdown) -> bool:
    if hasattr(svc, "get_will_encrypt"):            # pymobiledevice3 >= 11
        return bool(await _aw(svc.get_will_encrypt()))
    if hasattr(svc, "will_encrypt"):                # older releases (property)
        return bool(await _aw(svc.will_encrypt))
    try:
        return bool(await _aw(lockdown.get_value("com.apple.mobile.backup", "WillEncrypt")))
    except Exception:  # noqa: BLE001
        return False


async def _close_svc(svc) -> None:
    close = getattr(svc, "close", None)
    if close:
        try:
            await _aw(close())
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------- public API

def info(udid: str | None = None) -> IDevice:
    async def go():
        lockdown = await _connect(udid)
        svc = None
        try:
            svc = await _service(lockdown)
            cap = avail = None
            try:
                du = await _aw(lockdown.get_value("com.apple.disk_usage")) or {}
                cap = du.get("TotalDataCapacity")
                avail = du.get("TotalDataAvailable")
            except Exception:  # noqa: BLE001 — informational only
                pass
            return IDevice(
                udid=lockdown.udid,
                name=await _aw(lockdown.get_value(key="DeviceName")) or "",
                ios_version=await _aw(lockdown.get_value(key="ProductVersion")) or "",
                will_encrypt=await _will_encrypt(svc, lockdown),
                disk_capacity=int(cap) if cap else None,
                disk_available=int(avail) if avail else None,
            )
        finally:
            if svc is not None:
                await _close_svc(svc)
            await _close(lockdown)

    return _run(go())


def disable_encryption(backup_dir: str, current_password: str, udid: str | None = None) -> None:
    """Turn off 'Encrypt local backup'. The phone will ask for its passcode."""
    os.makedirs(backup_dir, exist_ok=True)

    async def go():
        lockdown = await _connect(udid)
        svc = None
        try:
            svc = await _service(lockdown)
            await _aw(svc.change_password(backup_directory=backup_dir, old=current_password, new=""))
        finally:
            if svc is not None:
                await _close_svc(svc)
            await _close(lockdown)

    _run(go())


def backup(backup_dir: str, udid: str | None = None, progress: Progress | None = None) -> str:
    """Full, unencrypted backup into backup_dir/<UDID>/. Returns that folder."""
    os.makedirs(backup_dir, exist_ok=True)
    cb = progress or (lambda _p: None)
    result: dict = {}

    async def go():
        lockdown = await _connect(udid)
        svc = None
        try:
            result["udid"] = lockdown.udid
            svc = await _service(lockdown)
            if await _will_encrypt(svc, lockdown):
                raise DeviceError(
                    "Backup encryption is ON for this iPhone. Untick 'Encrypt local backup' in Finder, "
                    "or let the wizard turn it off, then retry."
                )
            await _aw(svc.backup(full=True, backup_directory=backup_dir, progress_callback=cb))
        finally:
            if svc is not None:
                await _close_svc(svc)
            await _close(lockdown)

    _run(go())
    out = os.path.join(backup_dir, result["udid"])
    if not os.path.isfile(os.path.join(out, "Manifest.db")):
        raise DeviceError(f"Backup finished but {out}/Manifest.db is missing")
    return out


def restart(udid: str | None = None) -> None:
    """Restart the iPhone. After a failed restore iOS can keep its "Restore in Progress" screen up, ignore the side
    button and refuse every further restore (seen on iOS 27.2.1, 2026-12-16); this cleared it. Erases nothing."""
    async def go():
        from pymobiledevice3.services.diagnostics import DiagnosticsService  # type: ignore

        lockdown = await _connect(udid)
        try:
            svc = DiagnosticsService(lockdown)
            try:
                await _aw(svc.restart())
            finally:
                await _close_svc(svc)
        finally:
            await _close(lockdown)

    _run(go())


def restore(backup_dir: str, udid: str | None = None, *, system: bool = False, reboot: bool = True,
            progress: Progress | None = None) -> None:
    """Restore backup_dir (the folder that contains <UDID>/) to the phone. Call it only through
    `pipeline.ios_restore` / `ios_rollback`, which do the checks and want the typed phrase.

    `skip_apps`: by default pymobiledevice3 asks iOS to download every app in the backup again, and iOS will
    not open an app until that is done, even one that is installed. This is the same phone with its apps still
    on it, so we do not ask. Read in pymobiledevice3 11.77.0; the effect on a phone is unverified.

    `system=True` maps to `--system`; some iOS versions only restore app-group data with it
    (pymobiledevice3 issue #1053). We default to False and let the pipeline retry with True.
    """
    cb = progress or (lambda _p: None)

    async def go():
        lockdown = await _connect(udid)
        svc = None
        try:
            svc = await _service(lockdown)
            if "skip_apps" not in inspect.signature(svc.restore).parameters:
                raise DeviceError("This pymobiledevice3 is too old for a safe restore. Run start.sh again to update "
                                  "it. The iPhone was not changed.")
            await _aw(svc.restore(
                backup_directory=backup_dir, system=system, reboot=reboot, copy=False,
                settings=True, remove=False, password="", source=lockdown.udid, progress_callback=cb,
                skip_apps=True,
            ))
        finally:
            if svc is not None:
                await _close_svc(svc)
            await _close(lockdown)

    _run(go())

"""`chathaul serve` — long-lived JSON-lines engine used by the desktop GUI.

The GUI spawns this once as a Tauri *sidecar* and talks over stdin/stdout:

    →  {"id": "7", "cmd": "android.fetch", "args": {"serial": "R5C…", "key": "3409…"}}
    ←  {"id": "7", "type": "log",      "text": "→ Decrypting msgstore.db.crypt15 …"}
    ←  {"id": "7", "type": "progress", "stage": "android_pull", "pct": 42.0}
    ←  {"id": "7", "type": "data",     "key": "archive_stats", "value": {...}}
    ←  {"id": "7", "type": "result",   "data": {...}}          # terminal
    ←  {"id": "7", "type": "error",    "code": "wrong_key", "message": "…", "hint": "…"}  # terminal

Rules that keep the GUI simple and the user safe:
  * stdout carries ONLY protocol lines; everything else (library prints, warnings) goes to stderr.
  * Secrets (64-digit key, backup password) arrive inside request args and are never echoed.
  * One heavy action at a time (`busy` error otherwise); cheap queries run concurrently.
  * While an iPhone action runs, `devices` does not touch the iPhone (returns last-known info).
  * `ios.restore`, `ios.rollback` and `clean` need `confirm` with the exact phrase the person typed; the
    checks behind them are in `pipeline`, so no client can skip them.
  * `--app business` moves WhatsApp Business: every step then goes through `business.py` and its checks. `convert`
    also validates, and `ios.restore` also injects (`inject` is refused). `system` and `include_system` are not
    available. A work folder belongs to one app, and an engine for the other app refuses it.
  * `repair` puts the messages of an earlier transfer back in order, from a fresh `ios.backup`. With `chats`
    and `labelled` 0 there is nothing to restore; otherwise go on as after `convert` (`inject` unless Business, then
    `ios.restore`, which then sends only that WhatsApp's data). For Business it also adds the Android phone's labels.
    `state.repair` is a finished repair that is not on the iPhone yet, so a failed restore needs no new backup.
  * `ios.restart` restarts the iPhone, which clears a "Restore in Progress" screen left by a failed restore.
  * Every error carries a stable `code` so the GUI can show the right guidance.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import shutil
import sys
import threading
import traceback
from typing import Any, TextIO

from . import __version__, business, files, pipeline
from .android import adb, crypt15, keyfix
from .ios import backup as iosbackup
from .ios import device
from .reporting import Reporter

HEAVY = {"android.fetch", "android.pull_media", "ios.disable_encryption", "ios.backup", "convert", "repair",
         "inject", "ios.restore", "ios.rollback", "ios.restart", "clean"}
IOS_ACTIONS = {"ios.disable_encryption", "ios.backup", "ios.restore", "ios.rollback", "ios.restart"}


class RpcError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.hint = hint


_ctx = threading.local()

# Request/answer audit trail for engine.log: command names and error codes only, never args
# (they carry the 64-digit key and backup passwords). `devices` polling is left out for readability.
_rpc_log = logging.getLogger("chathaul.rpc")
_UNAUDITED = {"devices"}


class Transport:
    """Thread-safe JSON-lines writer bound to the real stdout."""

    def __init__(self, stream: TextIO):
        self.stream = stream
        self.lock = threading.Lock()

    def send(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=_json_default)
        with self.lock:
            self.stream.write(line + "\n")
            self.stream.flush()


def _json_default(o: Any):
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    if isinstance(o, bytes):
        return o.hex()
    return str(o)


class JsonReporter(Reporter):
    def __init__(self, transport: Transport, req_id: str):
        self.t = transport
        self.id = req_id
        self._last: dict[str, int] = {}

    def log(self, text: str) -> None:
        if text.strip():
            self.t.send({"id": self.id, "type": "log", "level": "info", "text": text.rstrip()})

    def progress(self, stage: str, pct: float, detail: str | None = None) -> None:
        p = int(pct)
        if p == self._last.get(stage) and p < 100:
            return                                    # don't flood the GUI with identical percents
        self._last[stage] = p
        msg: dict = {"id": self.id, "type": "progress", "stage": stage, "pct": round(float(pct), 1)}
        if detail:
            msg["detail"] = detail
        self.t.send(msg)

    def data(self, key: str, value: Any) -> None:
        self.t.send({"id": self.id, "type": "data", "key": key, "value": value})


class _LogForwarder(logging.Handler):
    """Routes Python logging (ours and pymobiledevice3's passcode prompts etc.) to the GUI."""

    def __init__(self, transport: Transport):
        super().__init__(level=logging.INFO)
        self.t = transport

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        if record.name.startswith("pymobiledevice3") and record.levelno < logging.WARNING:
            return
        if record.name == _rpc_log.name:            # the GUI already sees every protocol event
            return
        level = "error" if record.levelno >= logging.ERROR else record.levelname.lower()   # GUI knows 4 levels
        self.t.send({"id": getattr(_ctx, "req_id", None), "type": "log",
                     "level": level, "text": text, "logger": record.name})


# ------------------------------------------------------------------------------ error mapping

def classify(exc: BaseException) -> RpcError:
    if isinstance(exc, RpcError):
        return exc
    msg = (str(exc).splitlines() or [type(exc).__name__])[0]
    low = msg.lower()
    if isinstance(exc, crypt15.Crypt15Error):
        if "key must be" in low:
            return RpcError("bad_key", msg, "Automatic correction found no key that opens this backup. Paste the "
                            "64 digits WhatsApp showed you; spaces are fine.")
        return RpcError("wrong_key", "The key doesn\u2019t open this backup.",
                        "Correcting small typing mistakes did not help either. The key has more than one or two "
                        "mistakes, or the backup on the phone is older than the key. "
                        "Check the key, or in WhatsApp go to \u22ee \u203a Settings \u203a Chats \u203a Chat backup, "
                        "tap Back up, wait for it to finish, then try again.")
    if isinstance(exc, adb.AdbError):
        if "unauthorized" in low or "accept the usb debugging" in low:
            return RpcError("unauthorized", msg, "Look at the Android screen and tap Allow.")
        if "no android device" in low or "not connected" in low:
            return RpcError("no_android", msg, "Enable USB debugging and plug the phone in.")
        if "no .crypt15" in low:
            return RpcError("no_crypt15", msg, None)
        if "could not find whatsapp" in low:
            return RpcError("no_whatsapp", msg, None)
        if "adb not found" in low:
            return RpcError("no_adb", msg, "Install Google's Android platform-tools, then try again.")
        return RpcError("adb", msg)
    if isinstance(exc, device.DeviceError):
        if "no iphone" in low:
            return RpcError("no_iphone", msg, "Unlock the iPhone, plug it in, tap Trust.")
        if "dropped the connection" in low:            # before "locked": that message mentions both
            return RpcError("iphone_dropped", msg, "Unlock the iPhone and try again.")
        if "locked" in low:
            return RpcError("iphone_locked", msg, "Unlock the iPhone and try again.")
        if "trust" in low or "pairing" in low:
            return RpcError("pairing", msg, "Unlock the iPhone and tap 'Trust this computer'.")
        if "encryption is on" in low:
            return RpcError("encrypted_backup", msg, None)
        return RpcError("iphone", msg)
    if "mberrordomain/211" in low or "find my" in low:
        return RpcError("find_my", "The iPhone refused the restore because Find My iPhone is on.",
                        "Nothing on the iPhone has changed. On the iPhone: Settings \u203a your name \u203a Find My "
                        "\u203a Find My iPhone \u203a off (it asks for your Apple ID password). Then try again.")
    if "mberrordomain/105" in low or "needs more than" in low:
        return RpcError("disk_space", msg, "Free up space on this computer or use an external drive.")
    if isinstance(exc, business.NoSpace):
        return RpcError("disk_space", msg.replace(", or use --work with a folder on an external APFS drive", ""))
    if isinstance(exc, business.BackupTooOld):
        return RpcError("backup_too_old", msg.split(" Run backup-iphone")[0],
                        "Back up the iPhone again, then move the chats straight after.")
    if isinstance(exc, pipeline.NotConfirmed):
        return RpcError("not_confirmed", msg)
    if isinstance(exc, pipeline.PipelineError):
        if "encrypted" in low:
            return RpcError("encrypted_backup", msg)
        if "whatsapp data is not in this backup" in low:
            return RpcError("no_whatsapp_ios", msg,
                            "Install WhatsApp on the iPhone, register the same number, send one message.")
        if "outside the work directory" in low:
            return RpcError("bad_args", msg)
        return RpcError("pipeline", msg)
    if isinstance(exc, iosbackup.BackupError):
        if "encrypted" in low:
            return RpcError("encrypted_backup", msg)
        if "chatstorage.sqlite" in low and "not in backup" in low:
            return RpcError("no_whatsapp_ios", msg,
                            "Install WhatsApp on the iPhone, register the same number, send one message, "
                            "then back the iPhone up again.")
        return RpcError("backup", msg)
    if "the device reported an error" in low:
        return RpcError("iphone_refused", "The iPhone stopped with an error of its own.",
                        "Restart the iPhone, unlock it, and try again. The backup on this computer is still good.")
    return RpcError("internal", msg)


# ------------------------------------------------------------------------------ the engine

class Engine:
    def __init__(self, work: pipeline.Work, transport: Transport, *, business_app: bool = False):
        self.work = work
        self.business = business_app
        self.t = transport
        self.action_lock = threading.Lock()
        self.ios_busy = threading.Event()
        # Held while `devices` talks to the iPhone. On a real iPhone 13 (iOS 27.2) the backup service's
        # TLS handshake ran past pymobiledevice3's 10 s limit when a device poll was still connected, so
        # an iPhone action first waits for any in-flight probe instead of opening a second session.
        self.iphone_probe = threading.Lock()
        self.last_iphone: dict | None = None
        self.stop = threading.Event()
        tools = os.path.join(work.root, "tools", "platform-tools")
        if os.path.isdir(tools) and tools not in adb.EXTRA_DIRS:
            adb.EXTRA_DIRS.append(tools)

    # ---------------------------------------------------------------- dispatch
    def handle(self, req: dict) -> None:
        rid = str(req.get("id", ""))
        cmd = req.get("cmd")
        args = req.get("args") or {}
        if not isinstance(cmd, str) or not isinstance(args, dict):
            self.t.send({"id": rid, "type": "error", "code": "bad_args", "message": "cmd/args malformed"})
            return
        if cmd == "shutdown":
            self.t.send({"id": rid, "type": "result", "data": {"bye": True}})
            self.stop.set()
            return
        if cmd in HEAVY and bool(self.work.state.get("business")) != self.business:
            self.t.send({"id": rid, "type": "error", "code": "business_folder",
                         "message": "This work folder belongs to the other WhatsApp app (regular or Business)."})
            return
        fn = getattr(self, "cmd_" + cmd.replace(".", "_"), None)
        if fn is None:
            self.t.send({"id": rid, "type": "error", "code": "unknown_cmd", "message": f"unknown cmd {cmd}"})
            return
        if cmd not in _UNAUDITED:
            _rpc_log.info("\u2190 %s %s", rid, cmd)
        if cmd == "selftest":           # answered before the next line is read, so the end of input cannot cut it off
            self._run(rid, cmd, fn, args)
            return
        threading.Thread(target=self._run, args=(rid, cmd, fn, args), daemon=True).start()

    def _run(self, rid: str, cmd: str, fn, args: dict) -> None:
        _ctx.req_id = rid
        rep = JsonReporter(self.t, rid)
        heavy = cmd in HEAVY
        if heavy and not self.action_lock.acquire(blocking=False):
            self.t.send({"id": rid, "type": "error", "code": "busy",
                         "message": "Another step is still running."})
            return
        if cmd in IOS_ACTIONS:
            self.ios_busy.set()
            with self.iphone_probe:          # let a running `devices` probe finish first
                pass
        try:
            data = fn(rep, **args)
            self.t.send({"id": rid, "type": "result", "data": data if data is not None else {}})
            if cmd not in _UNAUDITED:
                _rpc_log.info("\u2192 %s result", rid)
        except TypeError as e:
            if "unexpected keyword" in str(e) or "required positional" in str(e):
                self.t.send({"id": rid, "type": "error", "code": "bad_args", "message": str(e)})
            else:
                self._error(rid, e)
        except Exception as e:  # noqa: BLE001
            self._error(rid, e)
        finally:
            if cmd in IOS_ACTIONS:
                self.ios_busy.clear()
            if heavy:
                self.action_lock.release()

    def _error(self, rid: str, exc: BaseException) -> None:
        err = classify(exc)
        payload = {"id": rid, "type": "error", "code": err.code, "message": str(err)}
        if err.hint:
            payload["hint"] = err.hint
        self.t.send(payload)
        if err.code == "internal":      # where it happened, without the message, which can quote personal data
            _rpc_log.error("%s at:\n%s", type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))
        if device_says := re.search(r"MBErrorDomain/\d+|'ErrorCode': \d+", str(exc)):   # the iPhone's own number for it
            _rpc_log.error("the iPhone answered %s", device_says[0])
        _rpc_log.info("\u2192 %s error %s", rid, err.code)     # code only: messages can name devices

    # ---------------------------------------------------------------- cheap queries
    def cmd_ping(self, rep: Reporter) -> dict:
        return {"version": __version__, "python": sys.version.split()[0], "platform": sys.platform,
                "work": self.work.root, "pid": os.getpid()}

    def cmd_selftest(self, rep: Reporter) -> dict:
        """Used by the build scripts: is everything the phone steps need inside the packaged engine?"""
        device.load_everything()
        return {"parts": len(device.PARTS)}

    def cmd_state(self, rep: Reporter) -> dict:
        w = self.work
        w.__init__(w.root)                       # re-read state.json from disk
        st = w.state
        folder = st.get("ios_backup", {}).get("folder")
        media_dir = w.media_dir
        try:
            adb_path: str | None = adb.find_adb()
        except adb.AdbError:
            adb_path = None
        return {
            "version": __version__,
            "work": w.root,
            "log_path": w.path("engine.log"),
            "free_bytes": shutil.disk_usage(w.root).free,
            "adb": adb_path,
            "iphone_driver": device.driver_ready(),
            "business": self.business,
            "stages": {
                # Business also needs `prepare` to have run to the end, or nothing can be converted.
                "android_decrypt": os.path.isfile(w.msgstore_db) and (not self.business or bool(st.get("prepared"))),
                "media": bool(media_dir and os.listdir(media_dir)),
                "media_skipped": bool(st.get("android_pull")) and not st.get("android_pull", {}).get("media_dir"),
                "ios_backup": bool(folder and os.path.isfile(os.path.join(folder, "Manifest.db"))),
                "convert": os.path.isfile(w.path("convert", "report.json")),
                "convert_media": bool(st.get("convert", {}).get("media_jobs")),
                "inject": bool(st.get("inject")),
                "ios_restore": bool(st.get("ios_restore")),
            },
            "repair": pipeline.finished_repair(w),
            "raw": st,
        }

    def cmd_devices(self, rep: Reporter) -> dict:
        out: dict = {"android": [], "android_error": None, "iphone": None, "iphone_error": None, "adb": None}
        try:
            out["adb"] = adb.find_adb()
            out["android"] = [dataclasses.asdict(d) for d in adb.devices()]
        except adb.AdbError as e:
            out["android_error"] = str(e).splitlines()[0]
        with self.iphone_probe:
            if self.ios_busy.is_set():       # re-checked under the lock: an action may have started meanwhile
                out["iphone"] = self.last_iphone
                out["iphone_busy"] = True
                return out
            try:
                info = device.info()
                self.last_iphone = out["iphone"] = _idevice_dict(info)
            except device.DeviceError as e:
                out["iphone_error"] = str(e).splitlines()[0]
            except Exception as e:  # noqa: BLE001 — pymobiledevice3 internals
                out["iphone_error"] = (str(e).splitlines() or [type(e).__name__])[0]
        return out

    def cmd_android_check(self, rep: Reporter, serial: str | None = None) -> dict:
        dev = adb.require_device(serial)
        root = adb.detect_wa_root(dev.serial, self.business)
        has_crypt15 = adb.has_crypt15(root, dev.serial)
        # `du` over the Media tree takes seconds on a full phone and the GUI re-asks until a backup
        # appears; only pay for it once there is something to decrypt.
        return {
            "serial": dev.serial, "model": dev.model, "root": root,
            "has_crypt15": has_crypt15,
            "media_bytes": adb.dir_size_bytes(f"{root}/Media", dev.serial) if has_crypt15 else None,
        }

    # ---------------------------------------------------------------- heavy actions
    def cmd_android_fetch(self, rep: Reporter, key: str, serial: str | None = None) -> dict:
        """Pull the encrypted database, decrypt it with `key`, read contacts, summarise. A key with a small mistake
        is corrected; `key_corrections` in the result says what was wrong."""
        if not keyfix.worth_trying(key):
            crypt15.parse_key(key)              # raises, and says what is wrong with it
        corrections: list[keyfix.Correction] = []

        def key_hex() -> str:
            """Called once the backup is here, because only the backup can tell which key is right."""
            rep("→ Checking the key …")
            match = keyfix.find(key, pipeline.newest_crypt15(self.work.path("android", "Databases")))
            if match is None:
                return crypt15.parse_key(key).hex()         # a well-formed key then fails as the wrong key
            corrections.extend(match.corrections)
            if corrections:
                rep("  the key had a small mistake, which was corrected")
            return match.key_hex

        dev = adb.require_device(serial)
        root = adb.detect_wa_root(dev.serial, self.business)
        if not adb.has_crypt15(root, dev.serial):
            raise RpcError("no_crypt15", adb.NO_CRYPT15_MSG)
        rep("→ Copying the encrypted database from the phone …")
        if self.business:
            business.prepare(self.work, backup_dir=None, key=key_hex, from_phone=True, serial=dev.serial,
                             include_media=False, out=rep)
            media_bytes = adb.dir_size_bytes(f"{root}/Media", dev.serial)
            self.work.save(android_pull={**self.work.state["android_pull"], "media_bytes": media_bytes})
            return {**self._summary(), "media_bytes": media_bytes, "key_corrections": corrections}
        adb.pull_databases(self.work.android_dir, root, serial=dev.serial)
        pipeline.android_decrypt(self.work, key_hex(), out=rep)
        contacts = adb.export_contacts(dev.serial)
        if contacts:
            files.write_private(self.work.path("android", "contacts.json"), json.dumps(contacts))
            rep(f"  read {len(contacts)} contact numbers for names")
        media_bytes = adb.dir_size_bytes(f"{root}/Media", dev.serial)
        self.work.save(android_pull={"root": root, "media_dir": None, "business": False, "media_pulled": [],
                                     "media_bytes": media_bytes},
                       android_serial=dev.serial)
        summary = self._summary()
        summary["media_bytes"] = media_bytes
        summary["key_corrections"] = corrections
        return summary

    def cmd_android_inspect(self, rep: Reporter) -> dict:
        if not os.path.isfile(self.work.msgstore_db):
            raise RpcError("pipeline", "No decrypted database yet.")
        summary = self._summary()
        summary["media_bytes"] = self.work.state.get("android_pull", {}).get("media_bytes")
        return summary

    def _summary(self) -> dict:
        archive = pipeline.load_archive(self.work)
        st = archive.stats()
        top = sorted(archive.chats, key=lambda c: -len(c.messages))[:12]
        return {
            "stats": st,
            "top_chats": [{"name": c.name or c.phone or c.jid, "messages": len(c.messages),
                           "is_group": c.is_group, "named": bool(c.name)} for c in top],
            "unnamed_chats": sum(1 for c in archive.chats if not c.is_group and not c.name),
        }

    def cmd_android_pull_media(self, rep: Reporter, serial: str | None = None) -> dict:
        dev = adb.require_device(serial or self.work.state.get("android_serial"))
        root = self.work.state.get("android_pull", {}).get("root") or \
            adb.detect_wa_root(dev.serial, self.business)
        rep("→ Copying photos, videos and voice notes (this is the slow part) …")
        pulled = adb.pull_media(self.work.android_dir, root, serial=dev.serial,
                                percent=lambda p: rep.progress("android_media", p))
        ap = dict(self.work.state.get("android_pull", {}))
        ap.update({"media_dir": self.work.path("android", "Media"), "media_pulled": pulled})
        self.work.save(android_pull=ap)
        return {"pulled": pulled, "bytes": adb.local_tree_bytes(self.work.path("android", "Media"))}

    def cmd_ios_info(self, rep: Reporter) -> dict:
        info = device.info()
        self.last_iphone = _idevice_dict(info)
        return self.last_iphone

    def cmd_ios_disable_encryption(self, rep: Reporter, password: str) -> dict:
        rep("→ Turning off backup encryption (enter the passcode on the iPhone if asked) …")
        device.disable_encryption(self.work.backup_root, password)
        info = device.info()
        self.last_iphone = _idevice_dict(info)
        if info.will_encrypt:
            raise RpcError("encrypted_backup", "Backup encryption is still on.",
                           "Check the password, or untick 'Encrypt local backup' in Finder.")
        return self.last_iphone

    def cmd_ios_backup(self, rep: Reporter, force: bool = False) -> dict:
        info = device.info()
        self.last_iphone = _idevice_dict(info)
        if info.will_encrypt:
            raise RpcError("encrypted_backup", "Backup encryption is on for this iPhone.")
        if self.business:           # no size estimate: the iPhone says what it needs (see business.space_errors)
            folder = business.backup_iphone(self.work, udid=info.udid, out=rep)
            return {"folder": folder, "pristine": self.work.state["ios_backup"]["pristine"]}
        free = shutil.disk_usage(self.work.root).free
        used = info.disk_used
        # macOS/APFS clones the pristine copy for free; elsewhere it is a second full copy.
        factor = 1.05 if sys.platform == "darwin" else 2.1
        if used and not force and free < used * factor:
            raise RpcError("disk_space",
                           f"The iPhone holds about {used / 1e9:.1f} GB but this computer has only "
                           f"{free / 1e9:.1f} GB free"
                           + ("" if factor < 2 else " (the untouched copy needs the same amount again)") + ".",
                           "Free up space \u2014 empty the Trash, clear Downloads, delete old iPhone backups \u2014 "
                           "then try again.")
        folder = pipeline.ios_backup(self.work, udid=info.udid, out=rep)
        return {"folder": folder, "pristine": self.work.state.get("ios_backup", {}).get("pristine")}

    def cmd_convert(self, rep: Reporter, media: bool = False, include_system: bool = False,
                    contacts_vcf: str | None = None) -> dict:
        if media and not self.work.media_dir:
            raise RpcError("bad_args", "No media was copied from the Android phone.",
                           "Go back to the Android step and copy media first.")
        if self.business:
            if include_system or contacts_vcf:
                raise RpcError("bad_args", "Not available for WhatsApp Business.")
            business.check_backup_age(self.work)        # before the long part, not only at the restore
            r = business.convert(self.work, include_media=media, out=rep)
            if not business.validate_conversion(self.work, out=rep):
                raise RpcError("validation_failed", "The converted chats did not pass the checks, so they cannot be "
                               "moved to the iPhone.", "Nothing on the iPhone has changed. The console shows which "
                               "check failed.")
            return self._converted(r, media)
        r = pipeline.convert(self.work, include_media=media, include_system=include_system,
                             contacts_vcf=contacts_vcf or None, out=rep)
        return self._converted(r, media)

    @staticmethod
    def _converted(r, media: bool) -> dict:
        d = dataclasses.asdict(r)
        d.pop("media_jobs", None)
        d["media"] = media
        return d

    def cmd_repair(self, rep: Reporter) -> dict:
        (business if self.business else pipeline).repair_order(self.work, out=rep)
        return pipeline.finished_repair(self.work) or {"chats": 0, "labels": 0, "labelled": 0}

    def cmd_ios_restart(self, rep: Reporter) -> dict:
        rep("→ Restarting the iPhone …")
        device.restart()
        return {}

    def cmd_inject(self, rep: Reporter) -> dict:
        if self.business:
            raise RpcError("bad_args", "For WhatsApp Business this is part of ios.restore.")
        pipeline.inject(self.work, out=rep)
        return {"media_files": self.work.state.get("inject", {}).get("media", 0)}

    def cmd_ios_restore(self, rep: Reporter, confirm: str = "", system: bool = False) -> dict:
        if self.business:
            self._no_system(system)
            pipeline.require_phrase(confirm, pipeline.RESTORE_PHRASE)
            business.migrate(self.work, ask=lambda *_: confirm, out=rep)
            return {"system": False}
        only_app = "repaired_chats" in self.work.state.get("convert", {})
        pipeline.ios_restore(self.work, confirm=confirm, system=system, only_app=only_app, out=rep)
        return {"system": system}

    @staticmethod
    def _no_system(system: bool) -> None:
        if system:
            raise RpcError("bad_args", "The fuller restore is not available for WhatsApp Business.")

    def cmd_ios_rollback(self, rep: Reporter, confirm: str = "", system: bool = False) -> dict:
        if self.business:
            self._no_system(system)
            pipeline.require_phrase(confirm, pipeline.ROLLBACK_PHRASE)
            business.rollback(self.work, ask=lambda *_: confirm, out=rep)
            return {"system": False}
        pipeline.ios_rollback(self.work, confirm=confirm, system=system, out=rep)
        return {"system": system}

    def cmd_clean(self, rep: Reporter, confirm: str = "") -> dict:
        """Delete everything personal: pulled data, decrypted DB, backups, state. Keeps tools/."""
        freed = pipeline.clean(self.work, confirm=confirm)
        if self.business:
            self.work.save(business=True)       # `clean` removed the marker that says which app this folder is for
        # engine.log can carry chat identifiers from library logging; it is held open by our handler
        # (mode "a", so truncating in place is safe on every platform) — empty it rather than delete it.
        log_path = self.work.path("engine.log")
        if os.path.isfile(log_path):
            with open(log_path, "w", encoding="utf-8"):
                pass
            _rpc_log.info("engine.log cleared by `clean`")
        rep(f"  deleted {freed / 1e9:.1f} GB of migration data")
        return {"freed_bytes": freed}


def _idevice_dict(info: device.IDevice) -> dict:
    d = dataclasses.asdict(info)
    d["disk_used"] = info.disk_used
    return d


# ------------------------------------------------------------------------------ entry point

def main(work_dir: str, stdin: TextIO | None = None, stdout: TextIO | None = None, *,
         business_app: bool = False) -> int:
    if stdout is None and hasattr(sys.stdout, "reconfigure"):
        # Windows consoles default to cp1252; the protocol (and our arrows/ellipses) are UTF-8.
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")  # type: ignore[union-attr]
    if stdin is None and hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    real_out = stdout or sys.stdout
    stdin = stdin or sys.stdin
    # Nothing but protocol may reach stdout: redirect stray prints from libraries to stderr.
    if stdout is None:
        sys.stdout = sys.stderr
    transport = Transport(real_out)
    work = business.open_work(work_dir) if business_app else pipeline.Work(work_dir)
    with work.locked():
        return _serve(work, stdin, transport, business_app)


def _serve(work: pipeline.Work, stdin: TextIO, transport: Transport, business_app: bool) -> int:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(_LogForwarder(transport))
    file_handler = logging.FileHandler(work.path("engine.log"), encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(file_handler)
    logging.captureWarnings(True)
    logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)      # its details name files and devices

    engine = Engine(work, transport, business_app=business_app)
    _rpc_log.info("engine %s started for %s: pid %s, python %s, %s, work %s",
                  __version__, "WhatsApp Business" if business_app else "WhatsApp", os.getpid(),
                  sys.version.split()[0], sys.platform, work.root)
    transport.send({"type": "hello", "version": __version__, "work": work.root, "pid": os.getpid()})

    try:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as e:
                transport.send({"id": None, "type": "error", "code": "bad_json", "message": str(e)})
                continue
            engine.handle(req)
            if engine.stop.is_set():
                break
    finally:
        # Why the engine is leaving tells GUI lifecycle problems apart: a `shutdown` request is the app
        # closing us on purpose; a closed stdin means the window (or its page) went away without one.
        _rpc_log.info("engine stopping: %s", "shutdown requested" if engine.stop.is_set() else "stdin closed")
        adb.stop_own_server()
        root.removeHandler(file_handler)
        file_handler.close()           # lets tests (and Windows) delete the work folder afterwards
    return 0

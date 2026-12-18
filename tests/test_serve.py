"""Drives the JSON-lines engine (`chathaul serve`) through a full offline migration with fake phones."""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import fixtures  # noqa: E402
from test_business import FakeIPhone  # noqa: E402
from test_wizard import KEY, FakePhones  # noqa: E402

from chathaul import business, pipeline, serve  # noqa: E402
from chathaul.android import adb  # noqa: E402
from chathaul.ios import backup as iosbackup  # noqa: E402
from chathaul.ios import device  # noqa: E402


class Harness:
    """In-process transport: feed requests, collect events per id."""

    def __init__(self, work_dir: str, *, business_app: bool = False):
        self.out = io.StringIO()
        self.transport = serve.Transport(self.out)
        work = business.open_work(work_dir) if business_app else pipeline.Work(work_dir)
        self.engine = serve.Engine(work, self.transport, business_app=business_app)
        self.n = 0

    def call(self, cmd: str, timeout: float = 30, **args) -> tuple[dict, list[dict]]:
        self.n += 1
        rid = str(self.n)
        start = self.out.tell()
        self.engine.handle({"id": rid, "cmd": cmd, "args": args})
        deadline = time.time() + timeout
        while time.time() < deadline:
            events = self._events_since(start, rid)
            final = [e for e in events if e["type"] in ("result", "error")]
            if final:
                return final[0], events
            time.sleep(0.02)
        raise AssertionError(f"{cmd} did not finish: {self._events_since(start, rid)}")

    def _events_since(self, pos: int, rid: str) -> list[dict]:
        with self.transport.lock:
            text = self.out.getvalue()[pos:]
        out = []
        for line in text.splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError as exc:                # pragma: no cover
                raise AssertionError(f"non-JSON on protocol stream: {line!r}") from exc
            if e.get("id") == rid:
                out.append(e)
        return out


def number_across_chats(db: str) -> None:
    """Leave an iPhone database the way ChatHaul did before 2026-12-16, with one message received since."""
    conn = sqlite3.connect(db)
    conn.execute("UPDATE ZWAMESSAGE SET ZSORT=500")
    conn.execute("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZISFROMME, ZMESSAGETYPE, ZSORT, ZCHATSESSION, ZMESSAGEDATE, "
                 "ZSTANZAID, ZTEXT) VALUES (2, 7, 1, 0, 0, 2, 1, 900000000.0, 'NEW', 'new')")
    conn.execute("UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER=3")
    conn.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=2 WHERE Z_NAME='WAMessage'")
    conn.commit()
    conn.close()


def order_in_backup(folder: str, domain: str, tmp: str) -> list[str]:
    with iosbackup.Backup(folder) as b:
        conn = sqlite3.connect(b.extract_chatstorage(tempfile.mkdtemp(dir=tmp), domain=domain))
    try:
        return [r[0] for r in conn.execute("SELECT ZSTANZAID FROM ZWAMESSAGE ORDER BY ZCHATSESSION, ZSORT")]
    finally:
        conn.close()


class ServeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phones = FakePhones(self.tmp.name)
        self.phones.will_encrypt = True
        self.patches = [
            mock.patch.object(adb, "find_adb", return_value="/fake/adb"),
            mock.patch.object(adb, "devices", self.phones.devices),
            mock.patch.object(adb, "detect_wa_root", return_value="/sdcard/Android/media/com.whatsapp/WhatsApp"),
            mock.patch.object(adb, "has_crypt15", return_value=True),
            mock.patch.object(adb, "pull_databases", self.phones.pull_databases),
            mock.patch.object(adb, "pull_media", self._pull_media_with_percent),
            mock.patch.object(adb, "export_contacts", return_value={"61400000002": "Alice"}),
            mock.patch.object(adb, "dir_size_bytes", return_value=1_500_000_000),
            mock.patch.object(device, "info", self._info),
            mock.patch.object(device, "disable_encryption", self.phones.disable_encryption),
            mock.patch.object(device, "backup", self.phones.backup),
            mock.patch.object(device, "restore", self.phones.restore),
            # the fake iPhone holds 28 GB: the results must not depend on this computer's free space
            mock.patch.object(serve.shutil, "disk_usage", return_value=mock.Mock(free=10**12)),
        ]
        for p in self.patches:
            p.start()
        self.h = Harness(os.path.join(self.tmp.name, "work"))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _info(self, udid=None):
        i = self.phones.info(udid)
        i.disk_capacity, i.disk_available = 128_000_000_000, 100_000_000_000   # 28 GB used
        return i

    def _pull_media_with_percent(self, dest, root, *, serial=None, progress=None, percent=None):
        if percent:
            percent(50.0)
        r = self.phones.pull_media(dest, root, serial=serial, progress=progress)
        if percent:
            percent(100.0)
        return r

    def test_full_flow(self):
        h = self.h
        final, _ = h.call("ping")
        self.assertEqual(final["type"], "result")
        self.assertIn("version", final["data"])

        final, _ = h.call("devices")
        self.assertEqual(final["data"]["iphone"]["name"], "Test iPhone")
        self.assertTrue(final["data"]["iphone"]["will_encrypt"])
        self.assertEqual(final["data"]["iphone"]["disk_used"], 28_000_000_000)

        # bad key -> stable error code, nothing written
        final, _ = h.call("android.fetch", key="nope")
        self.assertEqual((final["type"], final["code"]), ("error", "bad_key"))
        # wrong (but well-formed) key -> wrong_key with a hint about re-backing up
        final, _ = h.call("android.fetch", key="f" * 64)
        self.assertEqual(final["code"], "wrong_key")
        self.assertIn("Back up", final["hint"])

        final, events = h.call("android.fetch", key=KEY)
        self.assertEqual(final["type"], "result", final)
        self.assertEqual(final["data"]["stats"]["chats"], 2)
        self.assertEqual(final["data"]["top_chats"][0]["name"], "Alice")     # contacts applied
        self.assertTrue(any(e["type"] == "log" for e in events))

        final, events = h.call("android.pull_media")
        self.assertEqual(final["type"], "result")
        pcts = [e["pct"] for e in events if e["type"] == "progress" and e["stage"] == "android_media"]
        self.assertEqual(pcts[-1], 100.0)

        final, _ = h.call("state")
        st = final["data"]["stages"]
        self.assertTrue(st["android_decrypt"] and st["media"])
        self.assertFalse(st["ios_backup"])

        # backup refused while encryption is on; disable it (wrong pw first) then back up
        final, _ = h.call("ios.backup")
        self.assertEqual(final["code"], "encrypted_backup")
        final, _ = h.call("ios.disable_encryption", password="wrong")
        self.assertEqual(final["type"], "error")
        final, _ = h.call("ios.disable_encryption", password="pw")
        self.assertEqual(final["type"], "result")
        self.assertFalse(final["data"]["will_encrypt"])

        # disk-space guard uses the iPhone's used bytes vs free space here
        with mock.patch.object(serve.shutil, "disk_usage", return_value=mock.Mock(free=1_000_000_000)):
            final, _ = h.call("ios.backup")
        self.assertEqual(final["code"], "disk_space")
        final, events = h.call("ios.backup", force=True)
        self.assertEqual(final["type"], "result", final)
        self.assertTrue(os.path.isfile(os.path.join(final["data"]["folder"], "Manifest.db")))
        self.assertTrue(os.path.isdir(final["data"]["pristine"]))

        final, events = h.call("convert", media=False)
        self.assertEqual(final["type"], "result", final)
        self.assertEqual(final["data"]["messages_written"], 11)
        self.assertTrue(any(e["type"] == "data" and e["key"] == "archive_stats" for e in events))

        final, _ = h.call("inject")
        self.assertEqual(final["type"], "result")
        final, _ = h.call("ios.restore", confirm=pipeline.RESTORE_PHRASE)
        self.assertEqual(final["type"], "result")
        self.assertEqual(self.phones.restores[-1]["system"], False)

        # media pass rebuilds from the pristine copy
        final, _ = h.call("convert", media=True)
        self.assertEqual(final["data"]["media_linked"], 4)
        final, events = h.call("inject")
        self.assertEqual(final["data"]["media_files"], 4)
        self.assertTrue(any(e["type"] == "progress" and e["stage"] == "inject" for e in events))
        final, _ = h.call("ios.restore", system=True, confirm=pipeline.RESTORE_PHRASE)
        self.assertEqual(self.phones.restores[-1]["system"], True)

        final, _ = h.call("state")
        self.assertTrue(final["data"]["stages"]["ios_restore"])

        final, _ = h.call("ios.rollback", confirm=pipeline.ROLLBACK_PHRASE)
        self.assertEqual(final["type"], "result", final)
        for leftover in ("ios_verify", pipeline.TMP_PREFIX + "x"):
            os.makedirs(h.engine.work.path(leftover))
        os.makedirs(h.engine.work.path("tools"))
        final, _ = h.call("clean", confirm=pipeline.CLEAN_PHRASE)
        self.assertEqual([n for n in os.listdir(h.engine.work.root)], ["tools"])
        self.assertEqual(final["type"], "result")
        self.assertFalse(os.path.exists(h.engine.work.msgstore_db))
        final, _ = h.call("state")
        self.assertFalse(any(final["data"]["stages"].values()))

    def test_repair_for_regular_whatsapp_without_an_android_phone(self):
        self.phones.will_encrypt = False
        os.remove(self.phones.cs)
        fixtures.make_chatstorage(self.phones.cs)               # one chat with Alice
        self.assertEqual(self.h.call("repair")[0]["code"], "pipeline")              # no backup yet
        self.assertEqual(self.h.call("ios.backup")[0]["type"], "result")
        self.assertEqual(self.h.call("repair")[0]["data"]["chats"], 0)            # a healthy iPhone
        self.assertEqual(self.h.call("ios.restore", confirm=pipeline.RESTORE_PHRASE)[0]["type"], "error")
        number_across_chats(self.phones.cs)
        self.assertEqual(self.h.call("ios.backup")[0]["type"], "result")
        self.assertEqual(self.h.call("repair")[0]["data"]["chats"], 1)
        self.assertEqual(self.h.call("inject")[0]["type"], "result")
        self.assertEqual(self.h.call("ios.restore", confirm="yes")[0]["code"], "not_confirmed")
        self.assertEqual(self.h.call("ios.restore", confirm=pipeline.RESTORE_PHRASE)[0]["type"], "result")
        folder = self.h.engine.work.state["ios_backup"]["folder"]
        self.assertEqual(order_in_backup(folder, iosbackup.WA_GROUP_DOMAIN, self.tmp.name), ["K101", "NEW"])

    def test_nothing_destructive_without_the_phrase(self):
        self.phones.will_encrypt = False
        w = self.h.engine.work
        os.makedirs(w.android_dir)
        fixtures.make_msgstore(w.msgstore_db)
        for cmd in ("ios.backup", "convert", "inject"):
            self.assertEqual(self.h.call(cmd)[0]["type"], "result")
        for cmd in ("ios.restore", "ios.rollback", "clean"):
            for confirm in ({}, {"confirm": ""}, {"confirm": "yes"}, {"confirm": True}):
                with self.subTest(cmd, confirm=confirm):
                    self.assertEqual(self.h.call(cmd, **confirm)[0]["code"], "not_confirmed")
        self.assertEqual(self.phones.restores, [])
        self.assertTrue(os.path.isfile(w.msgstore_db))

    def test_business_folders_are_refused(self):
        self.h.engine.work.save(business=True)
        for cmd in sorted(serve.HEAVY):
            final, _ = self.h.call(cmd, confirm=pipeline.RESTORE_PHRASE)
            self.assertEqual(final["code"], "business_folder", cmd)
        self.assertEqual(self.phones.restores, [])

    def test_internal_errors_do_not_send_a_traceback(self):
        with mock.patch.object(adb, "find_adb", side_effect=RuntimeError("private detail")), \
                self.assertLogs("chathaul.rpc", level="ERROR") as cm:
            final, _ = self.h.call("devices")
            time.sleep(0.1)
        self.assertNotIn("trace", final)
        self.assertIn("RuntimeError at", cm.output[0])
        self.assertNotIn("private detail", "".join(cm.output))

    def test_busy_guard_and_devices_during_ios_action(self):
        h = self.h
        self.phones.will_encrypt = False
        os.makedirs(h.engine.work.path("android", "Databases"))
        fixtures.make_msgstore(h.engine.work.msgstore_db)

        gate = threading.Event()
        real_backup = self.phones.backup

        def slow_backup(backup_dir, udid=None, progress=None):
            gate.wait(5)
            return real_backup(backup_dir, udid, progress)

        with mock.patch.object(device, "backup", slow_backup):
            h.n += 1
            h.engine.handle({"id": str(h.n), "cmd": "ios.backup", "args": {"force": True}})
            time.sleep(0.1)
            final, _ = h.call("inject")
            self.assertEqual(final["code"], "busy")
            final, _ = h.call("devices")                       # cheap query still answers
            self.assertEqual(final["type"], "result")
            self.assertTrue(final["data"].get("iphone_busy"))  # ...but never touches the iPhone
            gate.set()
            time.sleep(0.5)
        final, _ = h.call("state")
        self.assertTrue(final["data"]["stages"]["ios_backup"])

    def test_error_classification(self):
        self.assertEqual(serve.classify(Exception("Device link error: {'ErrorCode': 211, ... MBErrorDomain/211")).code,
                         "find_my")
        self.assertEqual(serve.classify(Exception("device needs more than 11442486863 bytes free")).code,
                         "disk_space")
        self.assertEqual(serve.classify(adb.AdbError("Device found but state is 'unauthorized'. Accept the USB "
                                                     "debugging prompt on the phone.")).code, "unauthorized")
        self.assertEqual(serve.classify(device.DeviceError("No iPhone found over USB.")).code, "no_iphone")
        self.assertEqual(serve.classify(pipeline.PipelineError("WhatsApp data is not in this backup.")).code,
                         "no_whatsapp_ios")

    def test_rpc_audit_log_never_carries_args(self):
        """engine.log gets one line per request and per answer (never the args, which may hold secrets)."""
        with self.assertLogs("chathaul.rpc", level="INFO") as cm:
            final, _ = self.h.call("ping")
            self.assertEqual(final["type"], "result")
            final, _ = self.h.call("android.fetch", key="0" * 64, serial="R5C0")
            self.assertEqual((final["type"], final["code"]), ("error", "no_android"))   # no phone with that serial
        text = "\n".join(cm.output)
        self.assertIn("ping", text)
        self.assertIn("android.fetch", text)
        self.assertIn("result", text)
        self.assertIn("error", text)
        self.assertNotIn("0" * 64, text)
        self.assertNotIn("R5C0", text)

    def test_rpc_audit_log_skips_device_polling_and_stays_out_of_gui_console(self):
        with self.assertLogs("chathaul.rpc", level="INFO") as cm:
            self.h.call("devices")
            self.h.call("ping")
        self.assertFalse(any("devices" in line for line in cm.output), cm.output)
        # The GUI already sees every protocol event; the audit trail must not be echoed back to it.
        out = io.StringIO()
        fwd = serve._LogForwarder(serve.Transport(out))
        rec = logging.LogRecord("chathaul.rpc", logging.INFO, __file__, 1, "\u2190 1 ping", None, None)
        fwd.emit(rec)
        self.assertEqual(out.getvalue(), "")

    def test_unknown_argument_is_bad_args(self):
        final, _ = self.h.call("ping", bogus=1)
        self.assertEqual((final["type"], final["code"]), ("error", "bad_args"))

    def test_backup_without_whatsapp_never_becomes_the_pristine_copy(self):
        """Backing up before WhatsApp exists on the iPhone must not leave a WhatsApp-less pristine copy
        behind: the retry after installing WhatsApp has to produce a pristine copy convert() can use."""
        h = self.h
        self.phones.will_encrypt = False
        h.call("devices")                                   # FakePhones: first poll is 'unauthorized'
        final, _ = h.call("android.fetch", key=KEY)
        self.assertEqual(final["type"], "result", final)

        real_backup = self.phones.backup
        calls = {"n": 0}

        def backup_without_whatsapp_first(*a, **kw):
            folder = real_backup(*a, **kw)
            calls["n"] += 1
            if calls["n"] == 1:
                conn = sqlite3.connect(os.path.join(folder, "Manifest.db"))
                conn.execute("DELETE FROM Files WHERE relativePath LIKE 'ChatStorage.sqlite%'")
                conn.commit()
                conn.close()
            return folder

        pristine_dir = os.path.join(h.engine.work.path("ios_backup_pristine"), "UDID1")
        with mock.patch.object(device, "backup", backup_without_whatsapp_first):
            final, _ = h.call("ios.backup", force=True)
            self.assertEqual((final["type"], final["code"]), ("error", "no_whatsapp_ios"), final)
            self.assertFalse(os.path.isdir(pristine_dir))
            final, _ = h.call("ios.backup", force=True)
            self.assertEqual(final["type"], "result", final)
        with iosbackup.Backup(final["data"]["pristine"]) as b:
            self.assertTrue(b.has_whatsapp())
        final, _ = h.call("convert", media=False)
        self.assertEqual(final["type"], "result", final)

    def test_main_loop_over_pipes(self):
        stdin = io.StringIO('{"id":"a","cmd":"ping"}\nnot json\n{"id":"b","cmd":"shutdown"}\n')
        out = io.StringIO()
        rc = serve.main(os.path.join(self.tmp.name, "w2"), stdin=stdin, stdout=out)
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        types = [(line.get("id"), line["type"]) for line in lines]
        self.assertEqual(types[0], (None, "hello"))
        self.assertIn((None, "error"), types)        # bad json reported, loop continues
        self.assertIn(("b", "result"), types)
        # 'a' finishes on a thread; give it a moment then check it arrived
        time.sleep(0.2)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertTrue(any(line.get("id") == "a" and line["type"] == "result" for line in lines))
        shutil.rmtree(os.path.join(self.tmp.name, "w2"), ignore_errors=True)


class BusinessServeTests(unittest.TestCase):
    """`chathaul serve --app business`: what the desktop app does for WhatsApp Business."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.android = FakePhones(self.tmp.name)
        self.iphone = FakeIPhone(self.tmp.name)
        self.root_asked: list[bool] = []
        for target, name, fake in (
            (adb, "find_adb", lambda: "/fake/adb"),
            (adb, "require_device", lambda serial=None: adb.Device("R5C", "device", "SM_S911B")),
            (adb, "detect_wa_root", self._root),
            (adb, "has_crypt15", lambda *a: True),
            (adb, "pull_databases", self.android.pull_databases),
            (adb, "pull_media", lambda dest, root, *, serial=None, progress=None, percent=None:
                self.android.pull_media(dest, root, serial=serial, progress=progress)),
            (adb, "export_contacts", lambda serial=None: {"61400000002": "Alice"}),
            (adb, "dir_size_bytes", lambda *a: 1_000_000),
            (device, "info", self.iphone.info),
            (device, "backup", self.iphone.backup),
            (device, "restore", self.iphone.restore),
        ):
            p = mock.patch.object(target, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.h = Harness(os.path.join(self.tmp.name, "work"), business_app=True)

    def _root(self, serial=None, business=False):
        self.root_asked.append(business)
        return adb.WA_BUSINESS_MEDIA_ROOT

    def ok(self, cmd: str, **args) -> dict:
        final, events = self.h.call(cmd, **args)
        self.assertEqual(final["type"], "result", (cmd, final, events))
        return final["data"]

    def ready(self) -> None:
        self.ok("android.fetch", key=KEY)
        self.ok("android.pull_media")
        self.ok("ios.backup")

    def test_full_flow_uses_the_business_app_on_both_phones(self):
        self.assertTrue(self.ok("state")["business"])
        self.ok("android.check")
        self.ready()
        self.assertEqual(set(self.root_asked), {True})
        self.assertIn("prepared", self.h.engine.work.state)
        with mock.patch.object(business, "validate_conversion", wraps=business.validate_conversion) as validated:
            self.assertEqual(self.ok("convert", media=True)["media_linked"], 4)
        validated.assert_called_once()
        self.assertEqual(self.h.engine.work.state["convert"]["domain"], iosbackup.WA_BUSINESS_GROUP_DOMAIN)
        self.assertEqual(self.iphone.restored, [])
        self.ok("ios.restore", confirm=pipeline.RESTORE_PHRASE)
        self.assertEqual(self.iphone.restored, [self.h.engine.work.backup_root])
        self.assertTrue(self.ok("state")["stages"]["ios_restore"])
        self.ok("ios.rollback", confirm=pipeline.ROLLBACK_PHRASE)
        self.assertEqual(len(self.iphone.restored), 2)

    def test_repair_without_an_android_phone(self):
        number_across_chats(self.iphone.cs)
        self.ok("ios.backup")
        self.assertEqual(self.ok("repair")["chats"], 1)
        self.assertEqual(self.iphone.restored, [])
        self.assertEqual(self.h.call("ios.restore")[0]["code"], "not_confirmed")
        self.h.engine.work.state["ios_backup"]["taken"] -= 7 * 3600
        self.assertEqual(self.h.call("repair")[0]["code"], "backup_too_old")
        self.h.engine.work.state["ios_backup"]["taken"] += 7 * 3600
        self.ok("ios.restore", confirm=pipeline.RESTORE_PHRASE)
        self.assertEqual(len(self.iphone.restored), 1)
        folder = self.h.engine.work.state["ios_backup"]["folder"]
        self.assertEqual(order_in_backup(folder, business.DOMAIN, self.tmp.name), ["K101", "NEW"])

    def test_nothing_reaches_the_iphone_without_the_phrase_or_the_checks(self):
        self.ready()
        self.assertEqual(self.h.call("ios.restore", confirm=pipeline.RESTORE_PHRASE)[0]["type"], "error")
        self.ok("convert")
        for cmd in ("ios.restore", "ios.rollback", "clean"):
            for confirm in ({}, {"confirm": "yes"}, {"confirm": True}):
                self.assertEqual(self.h.call(cmd, **confirm)[0]["code"], "not_confirmed")
        for cmd, args in (("inject", {}), ("convert", {"include_system": True}),
                          ("ios.restore", {"confirm": pipeline.RESTORE_PHRASE, "system": True})):
            self.assertEqual(self.h.call(cmd, **args)[0]["code"], "bad_args")
        self.h.engine.work.state["ios_backup"]["taken"] -= 7 * 3600
        for cmd, args in (("convert", {}), ("ios.restore", {"confirm": pipeline.RESTORE_PHRASE})):
            self.assertEqual(self.h.call(cmd, **args)[0]["code"], "backup_too_old")
        self.assertEqual(self.iphone.restored, [])

    def test_failed_validation_stops(self):
        self.ready()
        with mock.patch.object(business, "validate_conversion", return_value=False):
            self.assertEqual(self.h.call("convert")[0]["code"], "validation_failed")

    def test_mistyped_key_is_corrected_and_never_logged(self):
        with self.assertLogs(level="INFO") as cm:
            final, events = self.h.call("android.fetch", key="abab" + "O" + KEY[5:])       # KEY has an "a" there
        self.assertEqual(final["data"]["key_corrections"], [{"position": 5, "typed": "o", "actual": "a"}])
        said = "".join(cm.output) + "".join(e.get("text", "") for e in events)
        self.assertNotIn(KEY[:12], said)
        self.assertIn("small mistake", said)
        self.assertEqual(self.ok("android.fetch", key=KEY)["key_corrections"], [])
        self.assertEqual(self.h.call("android.fetch", key="f" * 64)[0]["code"], "wrong_key")
        self.assertEqual(self.h.call("android.fetch", key="x" * 64)[0]["code"], "bad_key")

    def test_no_space_is_explained(self):
        refusal = RuntimeError("needs more than 63085705160 bytes free at /x, host reported 47542273152 "
                               "(MBErrorDomain/105)")
        with mock.patch.object(device, "backup", side_effect=refusal):
            final, _ = self.h.call("ios.backup")
        self.assertEqual(final["code"], "disk_space")
        self.assertIn("63.09 GB", final["message"])
        self.assertNotIn("--work", final["message"])

    def test_unfinished_decryption_is_not_offered_as_done(self):
        self.ok("android.fetch", key=KEY)
        self.h.engine.work.state.pop("prepared")
        self.h.engine.work.save()
        self.assertFalse(self.ok("state")["stages"]["android_decrypt"])

    def test_clean_keeps_the_folder_business(self):
        self.ok("android.fetch", key=KEY)
        self.ok("clean", confirm=pipeline.CLEAN_PHRASE)
        self.assertFalse(os.path.exists(self.h.engine.work.msgstore_db))
        self.ready()
        self.ok("convert")
        self.assertEqual(self.h.engine.work.state["convert"]["domain"], iosbackup.WA_BUSINESS_GROUP_DOMAIN)

    def test_a_folder_of_the_other_app_is_refused(self):
        regular = os.path.join(self.tmp.name, "regular")
        pipeline.Work(regular).save(android_pull={"business": False})
        with self.assertRaises(business.BusinessError):
            serve.main(regular, stdin=io.StringIO(), stdout=io.StringIO(), business_app=True)


if __name__ == "__main__":
    unittest.main()

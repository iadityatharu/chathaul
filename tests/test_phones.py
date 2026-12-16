"""Differences between phones: where Android keeps WhatsApp, and which Apple device gets picked."""

from __future__ import annotations

import os
import re
import shlex
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from chathaul.android import adb  # noqa: E402
from chathaul.ios import device  # noqa: E402
from chathaul.serve import classify  # noqa: E402

CURRENT, DATED = "msgstore.db.crypt15", "msgstore-2026-12-14.1.db.crypt15"
OLDER, INCREMENT = "msgstore-2026-12-09.1.db.crypt15", "msgstore-increment-1-2026-12-15.1.db.crypt15"


class AndroidTests(unittest.TestCase):
    def phone(self, dirs: dict[str, list[str]], *, has_ls_1: bool = True, eol: str = "\n") -> None:
        """A fake `adb shell` with these folders. `eol` is CRLF on Android 6 and older."""
        def shell(cmd, serial=None, check=True):
            for part in cmd.split("||"):
                words = shlex.split(part.replace("2>/dev/null", ""))
                self.assertEqual(words[0], "ls")
                if words[1] == "-1" and not has_ls_1:
                    continue
                if words[-1] in dirs:
                    return eol.join([*dirs[words[-1]], ""])
            return ""

        p = mock.patch.object(adb, "shell", shell)
        p.start()
        self.addCleanup(p.stop)

    def test_every_known_place(self):
        for business, roots in ((False, [adb.WA_MEDIA_ROOT, *adb.WA_MEDIA_ROOT_ALTS]),
                                (True, [adb.WA_BUSINESS_MEDIA_ROOT, *adb.WA_BUSINESS_MEDIA_ROOT_ALTS])):
            for root in roots:
                for eol in ("\n", "\r\n"):
                    with self.subTest(root, eol=eol):
                        self.phone({root + "/Databases": [CURRENT]}, has_ls_1=False, eol=eol)
                        self.assertEqual(adb.detect_wa_root(business=business), root)
                        self.assertEqual(adb.newest_backup(root), CURRENT)

    def test_folder_with_a_usable_backup_beats_a_leftover(self):
        self.phone({adb.WA_MEDIA_ROOT + "/Databases": ["msgstore.db.crypt14"], "/sdcard/WhatsApp/Databases": [CURRENT]})
        self.assertEqual(adb.detect_wa_root(), "/sdcard/WhatsApp")

    def test_second_copy_of_the_app_only_when_the_main_one_is_absent(self):
        for user in ("95", "999", "10"):        # Samsung, Xiaomi, work profile
            second = f"/storage/emulated/{user}/Android/media/com.whatsapp/WhatsApp"
            dirs = {"/storage/emulated": ["0", user, "obb"], second + "/Databases": [CURRENT]}
            with self.subTest(user):
                self.phone(dirs)
                self.assertEqual(adb.detect_wa_root(), second)
                self.phone({**dirs, adb.WA_MEDIA_ROOT + "/Databases": ["msgstore.db.crypt14"]})
                self.assertEqual(adb.detect_wa_root(), adb.WA_MEDIA_ROOT)

    def test_nothing_there(self):
        self.phone({})
        with self.assertRaisesRegex(adb.AdbError, "Could not find WhatsApp"):
            adb.detect_wa_root()

    def test_increments_alone_are_not_a_backup(self):
        self.phone({"/w/Databases": [INCREMENT]})
        self.assertFalse(adb.has_crypt15("/w"))

    def test_dated_backup_is_pulled_and_replaces_an_older_copy(self):
        self.phone({"/w/Databases": [OLDER, DATED, INCREMENT]})

        def pull(remote, local, *_a):
            with open(os.path.join(local, os.path.basename(remote)), "w"):
                pass

        with tempfile.TemporaryDirectory() as d, mock.patch.object(adb, "pull", pull):
            os.makedirs(os.path.join(d, "Databases"))
            pull("/w/" + CURRENT, os.path.join(d, "Databases"))
            self.assertEqual(os.listdir(adb.pull_databases(d, "/w")), [DATED])


class ToolTests(unittest.TestCase):
    def test_the_apps_own_adb_is_used_on_every_system(self):
        for system, exe, folder in (("darwin", "Contents/MacOS/chathaul-engine", "Contents/Resources"),
                                    ("win32", "chathaul-engine.exe", ""),
                                    ("linux", "usr/bin/chathaul-engine", "usr/lib/ChatHaul")):
            with self.subTest(system), tempfile.TemporaryDirectory() as d:
                d = os.path.realpath(d)
                name = "adb.exe" if os.name == "nt" else "adb"
                own = os.path.join(d, *folder.split("/"), "platform-tools", name)
                os.makedirs(os.path.dirname(own))
                with open(own, "w"):
                    pass
                with mock.patch.object(sys, "platform", system), mock.patch.object(sys, "frozen", True, create=True), \
                        mock.patch.object(sys, "executable", os.path.join(d, *exe.split("/"))), \
                        mock.patch.object(adb, "EXTRA_DIRS", []), \
                        mock.patch.object(adb.shutil, "which", return_value="/elsewhere/adb"):
                    self.assertEqual(os.path.normpath(adb._locate_adb()), os.path.normpath(own))
        self.assertEqual(adb._bundled_dirs(), [])           # from source: the adb that is installed

    def test_only_our_own_adb_server_is_stopped(self):
        for running, stopped in ((True, False), (False, True)):
            done = SimpleNamespace(returncode=0, stdout="", stderr="")
            with self.subTest(already_running=running), mock.patch.object(adb, "_started_server", False), \
                    mock.patch.object(adb, "find_adb", return_value="adb"), \
                    mock.patch.object(adb, "_server_running", return_value=running), \
                    mock.patch.object(adb.subprocess, "run", return_value=done) as ran:
                adb.devices()
                adb.stop_own_server()
                adb.stop_own_server()
            self.assertEqual([c.args[0][1] for c in ran.call_args_list].count("kill-server"), int(stopped))

    @unittest.skipUnless(device._pmd3_available(), "pymobiledevice3 not installed")
    def test_selftest_covers_every_part_we_use(self):
        with open(device.__file__, encoding="utf-8") as fh:
            used = set(re.findall(r"from (pymobiledevice3[\w.]*) import", fh.read()))
        self.assertEqual(set(device.PARTS), used)
        device.load_everything()

    def test_missing_iphone_driver_is_noticed(self):
        with mock.patch.object(device.socket, "create_connection", side_effect=ConnectionRefusedError), \
                mock.patch.object(device.sys, "platform", "win32"):
            self.assertFalse(device.driver_ready())
        with mock.patch.object(device.sys, "platform", "darwin"):
            self.assertTrue(device.driver_ready())


class AppleTests(unittest.TestCase):
    def pick(self, *devices: tuple[str, str, bool]) -> str:
        async def list_devices():
            return [SimpleNamespace(serial=s, is_usb=usb) for s, _c, usb in devices]

        async def device_class(serial):
            return next(c for s, c, _u in devices if s == serial)

        with mock.patch("pymobiledevice3.usbmux.list_devices", list_devices), \
                mock.patch.object(device, "_device_class", device_class):
            return device._run(device._find_iphone())

    def setUp(self):
        if not device._pmd3_available():
            self.skipTest("pymobiledevice3 not installed")

    def test_old_and_new_identifiers(self):
        for udid in ("a" * 40, "00008150-000A1B2C3D4E5F67"):       # up to iPhone X, and from the XS on
            self.assertEqual(self.pick((udid, "iPhone", True)), udid)

    def test_other_apple_devices_are_passed_over(self):
        self.assertEqual(self.pick(("PAD", "iPad", True), ("PHONE", "iPhone", True)), "PHONE")
        with self.assertRaisesRegex(device.DeviceError, "another Apple device"):
            self.pick(("PAD", "iPad", True))

    def test_never_guesses_between_two_iphones(self):
        with self.assertRaisesRegex(device.DeviceError, "Several iPhones"):
            self.pick(("A", "iPhone", True), ("B", "iPhone", True))

    def test_missing_apple_driver_is_explained(self):
        from pymobiledevice3.exceptions import ConnectionFailedToUsbmuxdError

        async def refused():
            raise ConnectionFailedToUsbmuxdError()

        for system, hint in (("win32", "Microsoft Store"), ("linux", "usbmuxd"), ("darwin", "Restart the Mac")):
            with self.subTest(system), mock.patch.object(device.sys, "platform", system), \
                    self.assertRaisesRegex(device.DeviceError, hint) as cm:
                device._run(refused())
            self.assertEqual(classify(cm.exception).code, "no_iphone")

    def test_wifi_only_iphones_do_not_count(self):
        self.assertEqual(self.pick(("A", "iPhone", False), ("A", "iPhone", True), ("B", "iPhone", False)), "A")
        with self.assertRaisesRegex(device.DeviceError, "No iPhone found"):
            self.pick(("A", "iPhone", False))


if __name__ == "__main__":
    unittest.main()

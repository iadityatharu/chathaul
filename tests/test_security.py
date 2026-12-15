"""One test per security finding. Offline, synthetic data, no phones."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import sqlite3
import stat
import sys
import tempfile
import unicodedata
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import fixtures  # noqa: E402

from chathaul import files, pipeline  # noqa: E402
from chathaul.android import adb, crypt15  # noqa: E402
from chathaul.ios import backup as iosbackup  # noqa: E402
from chathaul.ios import chatstorage, device  # noqa: E402

KEY = "0123456789abcdef" * 4
DOMAIN = iosbackup.WA_GROUP_DOMAIN


def write(path: str, data: bytes = b"x") -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = os.path.realpath(tmp.name)

    def out(self, line: str = "") -> None:
        pass


class MigrationTests(Base):
    """A work folder that has everything up to a converted database."""

    def setUp(self):
        super().setUp()
        self.cs = os.path.join(self.d, "cs.sqlite")
        fixtures.make_chatstorage(self.cs, with_existing_alice=False)
        self.restored: list[str] = []
        self.udid = "UDID1"
        for name, fn in {"info": lambda udid=None: device.IDevice(self.udid, "x", "27", False),
                         "backup": lambda root, udid=None, progress=None: self.fake_backup(root),
                         "restore": lambda root, **kw: self.restored.append(root)}.items():
            p = mock.patch.object(device, name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.work = pipeline.Work(os.path.join(self.d, "work"))
        os.makedirs(self.work.android_dir)
        fixtures.make_msgstore(self.work.msgstore_db)
        fixtures.make_media_tree(self.work.path("android", "Media"))
        pipeline.ios_backup(self.work, out=self.out)
        self.folder = self.work.state["ios_backup"]["folder"]

    def fake_backup(self, root: str) -> str:
        folder = os.path.join(root, "UDID1")
        shutil.rmtree(folder, ignore_errors=True)
        return fixtures.make_ios_backup(folder, self.cs)

    def ready(self):
        pipeline.convert(self.work, out=self.out)
        pipeline.inject(self.work, out=self.out)

    def restore(self):
        pipeline.ios_restore(self.work, confirm=pipeline.RESTORE_PHRASE, out=self.out)

    # H-01
    def test_restore_checks_hold_for_every_caller(self):
        self.ready()
        with self.assertRaises(pipeline.NotConfirmed):
            pipeline.ios_restore(self.work, confirm="yes", out=self.out)
        with self.assertRaises(pipeline.NotConfirmed):
            pipeline.ios_rollback(self.work, confirm=pipeline.RESTORE_PHRASE, out=self.out)
        self.udid = "OTHER"
        with self.assertRaisesRegex(pipeline.PipelineError, "not the one"):
            self.restore()
        self.udid = "UDID1"
        pristine = self.work.state["ios_backup"]["pristine"]
        os.rename(pristine, pristine + "x")
        with self.assertRaisesRegex(pipeline.PipelineError, "no way back"):
            self.restore()
        os.rename(pristine + "x", pristine)
        self.assertEqual(self.restored, [])
        self.restore()
        self.assertEqual(self.restored, [self.work.backup_root])

    def test_business_restore_needs_the_validated_database(self):
        self.ready()
        self.work.state["business"] = True
        for validated in ({}, {"sha256": "0" * 64}):
            self.work.state["validated"] = validated
            with self.assertRaisesRegex(pipeline.PipelineError, "not the ones that were validated"):
                self.restore()
        self.assertEqual(self.restored, [])

    # H-02
    def test_backup_never_deletes_outside_its_own_folder(self):
        copy = os.path.join(self.d, "copy")
        shutil.copytree(self.work.root, copy)
        copied = pipeline.Work(copy)                             # its state.json still names the original's backup
        for target in (self.folder, self.d, copied.root, copied.backup_root, copied.android_dir):
            copied.state["ios_backup"]["folder"] = target
            with self.subTest(target), self.assertRaisesRegex(pipeline.PipelineError, "Nothing was deleted"):
                pipeline.ios_backup(copied, out=self.out)
        link = os.path.join(copied.backup_root, "LINK")
        os.symlink(self.folder, link)
        copied.state["ios_backup"]["folder"] = link
        with self.assertRaisesRegex(pipeline.PipelineError, "Nothing was deleted"):
            pipeline.ios_backup(copied, out=self.out)
        self.assertTrue(os.path.isfile(os.path.join(self.folder, "Manifest.db")))
        self.assertTrue(os.path.isfile(copied.msgstore_db))

    # H-03
    def test_old_wal_on_the_iphone_cannot_change_the_new_database(self):
        """Plays the restore on real SQLite files: our files overwrite the phone's, others stay."""
        phone = os.path.join(self.d, "phone")
        os.makedirs(phone)
        live = os.path.join(phone, "ChatStorage.sqlite")
        shutil.copyfile(self.cs, live)
        conn = sqlite3.connect(live)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE leftover (x)")
        conn.execute("INSERT INTO leftover VALUES (randomblob(200000))")
        conn.commit()
        for s in ("-wal", "-shm"):
            shutil.copyfile(live + s, os.path.join(self.d, "old" + s))
        conn.close()
        for s in ("-wal", "-shm"):
            shutil.copyfile(os.path.join(self.d, "old" + s), live + s)

        self.ready()
        with iosbackup.Backup(self.folder) as b:
            for name in ("", "-wal", "-shm"):
                e = b.get(DOMAIN, iosbackup.CHATSTORAGE + name)
                if e:
                    shutil.copyfile(b.blob_path(e.file_id), live + name)
        conn = sqlite3.connect(live)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0], 11)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='leftover'").fetchone()[0], 0)

    # M-12
    def test_half_finished_injection_cannot_be_restored(self):
        self.ready()
        pipeline.convert(self.work, out=self.out)
        with mock.patch.object(iosbackup.Backup, "touch_status", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            pipeline.inject(self.work, out=self.out)
        again = pipeline.Work(self.work.root)                    # also after a restart
        with self.assertRaisesRegex(pipeline.PipelineError, "not completely in"):
            pipeline.ios_restore(again, confirm=pipeline.RESTORE_PHRASE, out=self.out)
        pipeline.inject(self.work, out=self.out)
        self.restore()

    def test_injection_checks_space_before_changing_anything(self):
        pipeline.convert(self.work, out=self.out)
        before = files.sha256(os.path.join(self.folder, "Manifest.db"))
        with mock.patch.object(pipeline, "free_bytes", return_value=1000), \
                self.assertRaisesRegex(pipeline.PipelineError, "Not enough free space"):
            pipeline.inject(self.work, out=self.out)
        self.assertEqual(files.sha256(os.path.join(self.folder, "Manifest.db")), before)

    def test_backup_changed_after_injection_is_refused(self):
        self.ready()
        with iosbackup.Backup(self.folder) as b:
            p = b.blob_path(b.get(DOMAIN, iosbackup.CHATSTORAGE).file_id)
        with open(p, "r+b") as fh:
            fh.seek(5000)
            fh.write(b"!!")
        with self.assertRaisesRegex(pipeline.PipelineError, "changed after"):
            self.restore()

    # L-02, M-01
    def test_edited_media_list_is_refused(self):
        pipeline.convert(self.work, out=self.out)
        secret = write(os.path.join(self.d, "secret"))
        good = os.path.join(self.work.media_dir, "WhatsApp Images", "IMG-001.jpg")
        for job in ({"local_file": secret, "relative_path": "Message/Media/a/b/c/x"},
                    {"local_file": good, "relative_path": "Library/Preferences/x.plist"},
                    {"local_file": good, "relative_path": "Message/Media/../../x"}):
            files.write_private(self.work.path("convert", "report.json"),
                                __import__("json").dumps({"media_jobs": [job]}))
            with self.subTest(job["relative_path"]), self.assertRaisesRegex(pipeline.PipelineError, "media list"):
                pipeline.inject(self.work, out=self.out)

    # L-01
    def test_symlink_does_not_count_as_inside_the_work_folder(self):
        outside = fixtures.make_ios_backup(os.path.join(self.d, "finder"), self.cs)
        link = os.path.join(self.work.backup_root, "LINK")
        os.symlink(outside, link)
        with self.assertRaisesRegex(pipeline.PipelineError, "outside the work directory"):
            pipeline.convert(self.work, backup_folder=link, out=self.out)

    # M-13
    def test_clean_removes_all_personal_data_and_nothing_else(self):
        self.ready()
        keep = write(os.path.join(self.work.root, "mine.txt"))
        with self.assertRaises(pipeline.NotConfirmed):
            pipeline.clean(self.work, confirm="")
        pipeline.clean(self.work, confirm=pipeline.CLEAN_PHRASE)
        self.assertEqual(os.listdir(self.work.root), [os.path.basename(keep)])

    # M-08
    def test_private_permissions(self):
        self.ready()
        mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)  # noqa: E731
        self.assertEqual(mode(self.work.root), 0o700)
        self.assertEqual(mode(self.work.state_path), 0o600)
        self.assertEqual(mode(self.work.path("convert", "report.json")), 0o600)
        existing = os.path.join(self.d, "shared")                # somebody's own folder is not ours to change
        os.makedirs(existing, mode=0o755)
        os.chmod(existing, 0o755)
        pipeline.Work(existing)
        self.assertEqual(mode(existing), 0o755)

    # L-05
    def test_one_process_per_work_folder(self):
        with self.work.locked():
            with self.assertRaisesRegex(pipeline.PipelineError, "already running"), \
                    pipeline.Work(self.work.root).locked():
                pass
        with self.work.locked():
            pass

    def test_interrupted_save_keeps_the_old_state(self):
        with mock.patch.object(files.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.work.save(x=1)
        self.assertNotIn("x", pipeline.Work(self.work.root).state)
        self.assertEqual([n for n in os.listdir(self.work.root) if n.endswith(".part")], [])


class MediaPathTests(Base):
    # M-01
    def test_paths_from_the_chat_database_stay_in_the_media_folder(self):
        root = os.path.join(self.d, "Media")
        good = write(os.path.join(root, "WhatsApp Images", "a.jpg"))
        secret = write(os.path.join(self.d, "secret.txt"))
        os.symlink(secret, os.path.join(root, "link.txt"))
        os.symlink(self.d, os.path.join(root, "dir"))
        find = lambda p: chatstorage._locate_media(p, root)  # noqa: E731
        self.assertEqual(find("Media/WhatsApp Images/a.jpg"), good)
        self.assertEqual(find("Media/WhatsApp Images/Sent/a.jpg"), good)
        for bad in ("Media/../secret.txt", "../secret.txt", "Media/" + secret, secret, "Media/link.txt",
                    "Media/dir/secret.txt", "Media/a\0b", "Media/..\\secret.txt", "", None):
            with self.subTest(bad):
                self.assertIsNone(find(bad))

    # M-02
    def test_backup_paths_are_ascii(self):
        for name in ("réçu.pdf", "تقرير.pdf", "नमस्ते.jpg", "a" * 300 + ".pdf", "..", "x/../y.pdf"):
            rel = chatstorage.media_relative_path("61400000002@s.whatsapp.net", chatstorage.ascii_filename(name))
            self.assertTrue(rel.isascii())
            self.assertLess(len(os.path.basename(rel)), 130)
            self.assertEqual(iosbackup.file_id("d", rel), iosbackup.file_id("d", unicodedata.normalize("NFD", rel)))
        self.assertTrue(chatstorage.ascii_filename("تقرير.pdf").endswith(".pdf"))
        self.assertEqual(chatstorage.media_relative_path("..", "f").split("/")[2], "_")

    def media_row(self, existing: tuple | None) -> sqlite3.Row:
        cs = os.path.join(self.d, f"{bool(existing)}.sqlite")
        fixtures.make_chatstorage(cs, with_existing_alice=False)
        if existing:
            conn = sqlite3.connect(cs)
            conn.execute("INSERT INTO ZWAMEDIAITEM (Z_PK, ZMEDIALOCALPATH, ZVCARDSTRING, ZVCARDNAME) VALUES (1,?,?,?)",
                         existing)
            conn.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=1 WHERE Z_NAME='WAMediaItem'")
            conn.commit()
            conn.close()
        db, media = os.path.join(self.d, "m.db"), os.path.join(self.d, "M")
        if not os.path.exists(db):
            fixtures.make_msgstore(db)
            fixtures.make_media_tree(media)
        from chathaul.android import msgstore
        w = chatstorage.Writer(cs)
        self.addCleanup(w.conn.close)
        self.report = w.import_archive(msgstore.parse(db), media_root=media)
        return w.conn.execute("SELECT i.* FROM ZWAMEDIAITEM i JOIN ZWAMESSAGE m ON m.Z_PK=i.ZMESSAGE "
                              "WHERE m.ZSTANZAID='K102'").fetchone()

    def test_media_rows_follow_reported_or_existing_convention(self):
        row = self.media_row(None)
        self.assertTrue(row["ZMEDIALOCALPATH"].startswith("Media/"))
        self.assertTrue(all(j.relative_path.startswith("Message/Media/") for j in self.report.media_jobs))
        self.assertEqual(row["ZVCARDSTRING"], "image/jpeg")
        self.assertEqual(len(row["ZVCARDNAME"]), 44)
        row = self.media_row(("Message/Media/x/a/b/c.jpg", None, None))       # this iPhone does it the old way
        self.assertTrue(row["ZMEDIALOCALPATH"].startswith("Message/Media/"))
        self.assertIsNone(row["ZVCARDSTRING"])
        self.assertIsNone(row["ZVCARDNAME"])


class BackupFolderTests(Base):
    def setUp(self):
        super().setUp()
        cs = os.path.join(self.d, "cs.sqlite")
        fixtures.make_chatstorage(cs)
        self.root = fixtures.make_ios_backup(os.path.join(self.d, "b"), cs)

    # M-10
    def test_crafted_file_ids_cannot_leave_the_backup(self):
        victim = write(os.path.join(self.d, "victim"))
        for fid in ("../victim", victim, "..", "", "A" * 40, "0" * 39 + "/"):
            with self.subTest(fid), self.assertRaises(iosbackup.BackupError):
                with iosbackup.Backup(self.root) as b:
                    b.conn.execute("UPDATE Files SET fileID=? WHERE relativePath='ChatStorage.sqlite-wal'", (fid,))
                    b.remove(DOMAIN, "ChatStorage.sqlite-wal")
            with self.subTest(fid), self.assertRaises(iosbackup.BackupError):
                with iosbackup.Backup(self.root) as b:
                    b.conn.execute("UPDATE Files SET fileID=? WHERE relativePath='ChatStorage.sqlite-wal'", (fid,))
                    b.extract(DOMAIN, "ChatStorage.sqlite-wal", os.path.join(self.d, "out"))
        self.assertTrue(os.path.isfile(victim))

    def test_links_inside_a_backup_are_not_followed(self):
        victim = write(os.path.join(self.d, "victim"), b"keep")
        with iosbackup.Backup(self.root) as b:
            p = b.blob_path(b.get(DOMAIN, iosbackup.CHATSTORAGE).file_id)
            os.remove(p)
            os.symlink(victim, p)
            with self.assertRaises(iosbackup.BackupError):
                b.extract(DOMAIN, iosbackup.CHATSTORAGE, os.path.join(self.d, "out"))
            b.put(DOMAIN, iosbackup.CHATSTORAGE, write(os.path.join(self.d, "new"), b"new"))
        with open(victim, "rb") as fh:
            self.assertEqual(fh.read(), b"keep")
        self.assertFalse(os.path.islink(p))

    def test_container_root_is_not_a_template(self):
        with iosbackup.Backup(self.root) as b:
            b.conn.execute("DELETE FROM Files WHERE flags=2")
            blob = iosbackup.build_mbfile("", 0, 0o040700, 1, 1, protection_class=7)
            b.conn.execute("INSERT INTO Files VALUES (?,?,'',2,?)", (iosbackup.file_id(DOMAIN, ""), DOMAIN, blob))
            b.ensure_dir(DOMAIN, "Message/x")
            self.assertEqual(iosbackup.read_mbfile(b.get(DOMAIN, "Message").blob)["ProtectionClass"], 0)

    def test_copy_is_independent_of_the_original(self):
        a = write(os.path.join(self.d, "a"), b"1")
        b = os.path.join(self.d, "b2")
        files.copy_file(a, b)
        with open(b, "wb") as fh:
            fh.write(b"2")
        with open(a, "rb") as fh:
            self.assertEqual(fh.read(), b"1")


class DeviceTests(unittest.TestCase):
    def run_restore(self, svc) -> None:
        async def same(*_a):
            return svc

        lockdown = mock.Mock(udid="U", spec=["udid"])

        async def connect(_udid):
            return lockdown

        with mock.patch.object(device, "_connect", connect), mock.patch.object(device, "_service", same), \
                mock.patch.object(device, "_run", asyncio.run):
            device.restore("/b")

    # M-11, M-03
    def test_restore_runs_once_and_does_not_ask_for_app_downloads(self):
        calls: list[dict] = []

        class Svc:
            async def restore(self, skip_apps=False, **kw):
                calls.append({"skip_apps": skip_apps, **kw})
                raise TypeError("half-way through")

        with self.assertRaises(TypeError):
            self.run_restore(Svc())
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0]["skip_apps"], True)
        self.assertIs(calls[0]["remove"], False)

    def test_too_old_library_is_refused_before_anything_is_sent(self):
        class Svc:
            async def restore(self, **kw):
                raise AssertionError("must not be called")

        with self.assertRaisesRegex(device.DeviceError, "not changed"):
            self.run_restore(Svc())

    def test_installed_library_has_what_we_rely_on(self):
        try:
            from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
        except ImportError:
            self.skipTest("pymobiledevice3 not installed")
        import inspect
        names = set(inspect.signature(Mobilebackup2Service.restore).parameters)
        self.assertLessEqual({"backup_directory", "system", "reboot", "copy", "settings", "remove", "password",
                              "source", "progress_callback", "skip_apps"}, names)


class DecryptTests(Base):
    def encrypted(self) -> bytes:
        return crypt15.encrypt_bytes(crypt15.SQLITE_MAGIC + b"\0" * 100_000, KEY)

    # L-03
    def test_tampered_backup_is_always_rejected(self):
        data = bytearray(self.encrypted())
        data[-30] ^= 1
        with self.assertRaises(crypt15.Crypt15Error):
            crypt15.decrypt_bytes(bytes(data), KEY)
        with self.assertRaises(TypeError):
            crypt15.decrypt_bytes(bytes(data), KEY, force=True)

    # L-04
    def test_decompression_is_limited(self):
        with mock.patch.object(crypt15, "MAX_PLAIN", 50_000), self.assertRaises(crypt15.Crypt15Error):
            crypt15.decrypt_bytes(self.encrypted(), KEY)
        with self.assertRaises(crypt15.Crypt15Error):
            crypt15._finish(zlib.compress(crypt15.SQLITE_MAGIC * 100)[:-6])

    def test_a_typo_in_a_key_file_is_reported_as_a_typo(self):
        good = write(os.path.join(self.d, "k"), "\n".join(KEY[i:i + 4] for i in range(0, 64, 4)).encode())
        self.assertEqual(crypt15.parse_key(good).hex(), KEY)
        for text, hint in ((KEY[:16] + "абсс" + KEY[20:], "position 17, 18, 19, 20"), (KEY[:-1], "63 characters"),
                           (KEY[:35] + "g" + KEY[36:], "position 36")):
            p = write(os.path.join(self.d, "bad"), text.encode())
            with self.assertRaisesRegex(crypt15.Crypt15Error, hint) as cm:
                crypt15.parse_key(p)
            self.assertNotIn(KEY[:8], str(cm.exception))
        binary = write(os.path.join(self.d, "bin"), b"\xac\xed\x00\x05" + b"j" * 100 + bytes.fromhex("f" * 64))
        self.assertEqual(crypt15.parse_key(binary).hex(), "f" * 64)


class AdbTests(Base):
    # L-06
    def test_phone_paths_are_quoted(self):
        root = '/sdcard/$(touch pwned)`id`";reboot;\''
        sent: list[str] = []
        with mock.patch.object(adb, "shell", side_effect=lambda cmd, *a, **k: sent.append(cmd) or ""):
            adb.list_backups(root)
            adb.dir_size_bytes(root)
            adb.pull_media(self.d, root)
        self.assertEqual(shlex.split(sent[0])[2], root + "/Databases")
        self.assertEqual(shlex.split(sent[1])[2], root)
        self.assertTrue(all(len(shlex.split(c)) == 7 for c in sent[2:]))

    # L-07
    @unittest.skipUnless(sys.platform == "darwin", "macOS signature check")
    def test_unsigned_adb_is_refused(self):
        fake = write(os.path.join(self.d, "adb"), b"#!/bin/sh\ntouch " + self.d.encode() + b"/ran\n")
        os.chmod(fake, 0o755)
        with mock.patch.object(adb, "EXTRA_DIRS", [self.d]), self.assertRaisesRegex(adb.AdbError, "not signed by Google"):
            adb.run(["devices"])
        self.assertFalse(os.path.exists(os.path.join(self.d, "ran")))


if __name__ == "__main__":
    unittest.main()

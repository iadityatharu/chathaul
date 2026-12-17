"""WhatsApp Business workflow: offline, synthetic data, fake iPhone."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import shlex
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import fixtures  # noqa: E402

from chathaul import business, cli, pipeline  # noqa: E402
from chathaul.android import adb, crypt15, localbackup, msgstore  # noqa: E402
from chathaul.ios import backup as iosbackup  # noqa: E402
from chathaul.ios import chatstorage, device, validate  # noqa: E402

KEY = "0123456789abcdef" * 4
UDID = "UDID1"


def ld(num: int, data: bytes) -> bytes:
    return bytes([num << 3 | 2, len(data)]) + data


def make_crypt14(salt: bytes = b"s" * 32, *, pad: int = 0, flag: bool = False, body: bytes = b"x" * 500) -> bytes:
    """Same layout as the real files: header, opaque ciphertext, GCM tag, MD5 of everything before it."""
    inner = ld(1, b"\x00\x01") + ld(2, b"2") + ld(3, salt) + ld(4, b"g" * 16) + ld(5, b"i" * 16)
    header = b"\x08\x00" + ld(2, inner) + ld(4, ld(1, b"2.26.48.77") + b"\x20\x01" * pad)
    n = len(header)
    prefix = bytes([n]) if n < 128 else bytes([n & 0x7F | 0x80, n >> 7])
    data = prefix + (b"\x01" if flag else b"") + header + body + b"t" * 16
    return data + hashlib.md5(data).digest()


def write(path: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def tree_hash(root: str) -> dict[str, str]:
    return {os.path.relpath(os.path.join(d, f), root): localbackup.sha256(os.path.join(d, f))
            for d, _s, files in os.walk(root) for f in files}


class FormatTests(unittest.TestCase):
    def test_key_source_detection(self):
        for data in (make_crypt14(), make_crypt14(pad=30), make_crypt14(flag=True)):
            self.assertEqual(localbackup.read_key_source(data)[0], localbackup.APP_KEY)
        enc = crypt15.encrypt_bytes(b"SQLite format 3\x00" + b"z" * 64, KEY)
        self.assertEqual(localbackup.read_key_source(enc)[0], localbackup.USER_KEY)

    def test_key_generations_are_told_apart(self):
        a, b, c = (localbackup.read_key_source(make_crypt14(s * 32))[1] for s in (b"a", b"a", b"b"))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_garbage_header_is_rejected(self):
        for junk in (b"", b"\xff" * 64, b"SQLite format 3\x00" + b"\x00" * 64):
            with self.assertRaises(crypt15.Crypt15Error):
                localbackup.read_key_source(junk)

    def test_checksum_detects_damage_and_truncation(self):
        with tempfile.TemporaryDirectory() as d:
            good = make_crypt14()
            self.assertTrue(localbackup.checksum_ok(write(os.path.join(d, "a"), good)))
            flipped = bytearray(good)
            flipped[300] ^= 1
            self.assertFalse(localbackup.checksum_ok(write(os.path.join(d, "b"), bytes(flipped))))
            self.assertFalse(localbackup.checksum_ok(write(os.path.join(d, "c"), good[:-40])))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.src = os.path.join(self.d, "copy", "WhatsApp Business")
        self.log: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def out(self, line: str = "") -> None:
        self.log.append(line)

    @property
    def text(self) -> str:
        return "\n".join(self.log)

    def make_android(self, *, crypt: int = 15) -> None:
        """A Business folder; media folders and paths use the Business names."""
        db = os.path.join(self.d, "plain.db")
        fixtures.make_msgstore(db)
        conn = sqlite3.connect(db)
        conn.execute("UPDATE message_media SET file_path = replace(file_path, '/WhatsApp ', '/WhatsApp Business ')")
        conn.execute("UPDATE message_media SET mime_type='audio/ogg' WHERE message_row_id=103")
        conn.execute("UPDATE chat SET archived=1 WHERE _id=11")
        conn.execute("CREATE TABLE labels (_id INTEGER PRIMARY KEY, label_name TEXT)")
        conn.execute("INSERT INTO labels VALUES (1, 'SecretLabel')")
        conn.commit()
        conn.close()
        with open(db, "rb") as fh:
            data = crypt15.encrypt_bytes(fh.read(), KEY) if crypt == 15 else make_crypt14()
        write(os.path.join(self.src, "Databases", f"msgstore.db.crypt{crypt}"), data)
        plain_media = os.path.join(self.d, "m")
        fixtures.make_media_tree(plain_media)
        for name in os.listdir(plain_media):
            shutil.copytree(os.path.join(plain_media, name),
                            os.path.join(self.src, "Media", name.replace("WhatsApp ", "WhatsApp Business ")))


class InventoryTests(Base):
    def test_roles_and_newer_increments(self):
        db = os.path.join(self.src, "Databases")
        for name in ("msgstore.db.crypt14", "msgstore-2026-12-13.1.db.crypt14",
                     "msgstore-increment-1-2026-12-15.1.db.crypt14"):
            write(os.path.join(db, name), make_crypt14())
        write(os.path.join(self.src, "Backups", "smb_backup.db.crypt14"), make_crypt14())
        os.utime(os.path.join(db, "msgstore.db.crypt14"), (1000, 1000))
        inv = localbackup.scan(os.path.join(self.d, "copy"), verify=True)      # the parent folder works too
        self.assertTrue(inv.business)
        self.assertEqual([f.role for f in inv.files], ["snapshot", "increment", "latest", "auxiliary"])
        self.assertEqual(len(inv.newer_increments), 1)
        self.assertTrue(all(f.checksum_ok for f in inv.files))

    def test_crypt15_is_preferred_once_it_exists(self):
        self.make_android(crypt=15)
        write(os.path.join(self.src, "Databases", "msgstore.db.crypt14"), make_crypt14())
        self.assertEqual(localbackup.scan(self.src).latest.crypt, 15)

    def test_validate_backup_flags_damage(self):
        p = write(os.path.join(self.src, "Databases", "msgstore.db.crypt14"), make_crypt14())
        self.assertTrue(business.validate_backup(self.src, out=self.out))
        with open(p, "r+b") as fh:
            fh.seek(250)
            fh.write(b"!")
        self.assertFalse(business.validate_backup(self.src, out=self.out))

    def test_missing_folder(self):
        with self.assertRaises(localbackup.LocalBackupError):
            localbackup.scan(self.d)


class FakeIPhone:
    def __init__(self, tmp: str):
        self.cs = os.path.join(tmp, "iphone.sqlite")
        fixtures.make_chatstorage(self.cs)                   # one chat with Alice already there
        conn = sqlite3.connect(self.cs)                       # … whose K101 both phones have, at the same time
        conn.execute("UPDATE ZWAMESSAGE SET ZMESSAGEDATE=?", (chatstorage.to_cocoa(1_726_000_002_000),))
        conn.commit()
        conn.close()
        self.udid = UDID
        self.restored: list[str] = []
        self.used = 1000

    def info(self, udid=None):
        return device.IDevice(self.udid, "Test", "27.2.1", False, self.used, 0)

    def backup(self, backup_dir, udid=None, progress=None):
        folder = os.path.join(backup_dir, self.udid)
        shutil.rmtree(folder, ignore_errors=True)
        # The same phone also has regular WhatsApp, whose data must never be touched.
        fixtures.make_ios_backup(folder, self.cs)
        conn = sqlite3.connect(os.path.join(folder, "Manifest.db"))
        for rel, fid, flags, blob in conn.execute("SELECT relativePath, fileID, flags, file FROM Files").fetchall():
            new = iosbackup.file_id(business.DOMAIN, rel)
            conn.execute("INSERT INTO Files VALUES (?,?,?,?,?)", (new, business.DOMAIN, rel, flags, blob))
            src = os.path.join(folder, fid[:2], fid)
            if os.path.isfile(src):
                with open(src, "rb") as fh:
                    write(os.path.join(folder, new[:2], new), fh.read())
        conn.commit()
        conn.close()
        write(os.path.join(folder, "Info.plist"), b"x")
        return folder

    def restore(self, backup_dir, udid=None, *, system=False, reboot=True, progress=None):
        self.restored.append(backup_dir)


class WorkflowTests(Base):
    def setUp(self):
        super().setUp()
        self.phone = FakeIPhone(self.d)
        for name in ("info", "backup", "restore"):
            p = mock.patch.object(device, name, getattr(self.phone, name))
            p.start()
            self.addCleanup(p.stop)
        self.make_android()
        self.work = business.open_work(os.path.join(self.d, "work"))

    def prepare(self):
        return business.prepare(self.work, backup_dir=self.src, key=lambda: KEY, out=self.out)

    def to_converted(self):
        self.prepare()
        business.backup_iphone(self.work, out=self.out)
        return business.convert(self.work, out=self.out)

    def confirm_with(self, answer: str):
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        return (mock.patch.object(business.sys, "stdin", stdin),
                mock.patch("builtins.input", return_value=answer))

    def run_confirmed(self, fn, answer: str):
        a, b = self.confirm_with(answer)
        with a, b:
            fn(self.work, out=self.out)

    def test_crypt14_is_refused_with_a_way_forward(self):
        os.remove(os.path.join(self.src, "Databases", "msgstore.db.crypt15"))
        write(os.path.join(self.src, "Databases", "msgstore.db.crypt14"), make_crypt14())
        asked = mock.Mock()
        with self.assertRaisesRegex(business.BusinessError, "crypt15"):
            business.prepare(self.work, backup_dir=self.src, key=asked, out=self.out)
        asked.assert_not_called()                             # never ask for a key that cannot help

    def test_original_backup_is_never_modified(self):
        before = tree_hash(self.src)
        self.to_converted()
        business.validate_conversion(self.work, out=self.out)
        business.dry_run(self.work, out=self.out)
        self.assertEqual(tree_hash(self.src), before)

    def test_work_folder_inside_the_backup_is_refused(self):
        inside = business.open_work(os.path.join(self.src, "work"))
        with self.assertRaisesRegex(business.BusinessError, "inside one another"):
            business.prepare(inside, backup_dir=self.src, key=lambda: KEY, out=self.out)

    def test_wrong_key_leaves_nothing_prepared(self):
        with self.assertRaises(crypt15.Crypt15Error):
            business.prepare(self.work, backup_dir=self.src, key=lambda: "f" * 64, out=self.out)
        self.assertNotIn("prepared", self.work.state)

    def test_business_media_is_found_and_voice_notes_recognised(self):
        rep = self.to_converted()
        self.assertEqual((rep.media_linked, rep.media_missing), (4, 1))
        conn = sqlite3.connect(self.work.path("convert", "ChatStorage.sqlite"))
        self.assertEqual(conn.execute("SELECT ZMESSAGETYPE FROM ZWAMESSAGE WHERE ZSTANZAID='K103'").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT ZARCHIVED FROM ZWACHATSESSION WHERE ZCONTACTJID=?",
                                      (fixtures.GROUP,)).fetchone()[0], 1)
        conn.close()

    def test_only_the_business_app_is_changed(self):
        self.to_converted()
        folder = self.work.state["ios_backup"]["folder"]
        with iosbackup.Backup(folder) as b:
            regular = b.blob_path(b.get(iosbackup.WA_GROUP_DOMAIN, iosbackup.CHATSTORAGE).file_id)
        before = localbackup.sha256(regular)
        pipeline.inject(self.work, out=self.out)
        self.assertEqual(localbackup.sha256(regular), before)
        with iosbackup.Backup(folder) as b:
            self.assertEqual([e for e in b.list_domain(iosbackup.WA_GROUP_DOMAIN, "Message/Media/")], [])
            self.assertTrue(b.list_domain(business.DOMAIN, "Message/Media/"))

    def test_conversion_validates_and_reports_gaps(self):
        self.to_converted()
        self.assertTrue(business.validate_conversion(self.work, out=self.out), self.text)
        self.assertIn("business labels: 1", self.text)
        self.assertIn("replies kept as plain messages without the quote: 1", self.text)
        self.assertIn("system notices, deleted messages and unreadable rows: 2", self.text)
        for private in ("hi from alice", "61400000002", "SecretLabel", "Family", KEY):
            self.assertNotIn(private, self.text)

    def test_validation_catches_every_kind_of_damage(self):
        damage = {
            "missing": "DELETE FROM ZWAMESSAGE WHERE ZSTANZAID='K100'",
            "text": "UPDATE ZWAMESSAGE SET ZTEXT='x' WHERE ZSTANZAID='K100'",
            "time": "UPDATE ZWAMESSAGE SET ZMESSAGEDATE=ZMESSAGEDATE+978307200 WHERE ZSTANZAID='K100'",
            "direction": "UPDATE ZWAMESSAGE SET ZISFROMME=1 WHERE ZSTANZAID='K100'",
            "existing": "UPDATE ZWAMESSAGE SET ZTEXT='x' WHERE Z_PK=1",
            "existing chat": "UPDATE ZWACHATSESSION SET ZCONTACTJID='x@s.whatsapp.net' WHERE Z_PK=1",
            "duplicate": "UPDATE ZWAMESSAGE SET ZSTANZAID='K104' WHERE ZSTANZAID='K105'",
            "dangling": "UPDATE ZWAMESSAGE SET ZMEDIAITEM=9999 WHERE ZSTANZAID='K102'",
            "counter": "UPDATE Z_PRIMARYKEY SET Z_MAX=1 WHERE Z_NAME='WAMessage'",
        }
        self.to_converted()
        db = self.work.path("convert", "ChatStorage.sqlite")
        with open(db, "rb") as fh:
            good = fh.read()
        for name, sql in damage.items():
            with self.subTest(name):
                write(db, good)
                conn = sqlite3.connect(db)
                conn.execute(sql)
                conn.commit()
                conn.close()
                self.assertFalse(business.validate_conversion(self.work, out=self.out))
                self.assertNotIn("validated", self.work.state)

    def test_second_iphone_backup_keeps_newer_messages(self):
        self.to_converted()
        conn = sqlite3.connect(self.phone.cs)                 # a message arrives on the iPhone, then a new backup
        conn.execute("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZISFROMME, ZMESSAGETYPE, ZSORT, ZCHATSESSION, "
                     "ZMESSAGEDATE, ZSTANZAID, ZTEXT) VALUES (2, 7, 1, 0, 0, 2, 1, 800000000.0, 'NEW', 'new')")
        conn.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=2 WHERE Z_NAME='WAMessage'")
        conn.commit()
        conn.close()
        business.backup_iphone(self.work, out=self.out)
        business.convert(self.work, out=self.out)
        conn = sqlite3.connect(self.work.path("convert", "ChatStorage.sqlite"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZSTANZAID='NEW'").fetchone()[0], 1)
        conn.close()
        self.assertTrue(business.validate_conversion(self.work, out=self.out))

    def whatsapp_receives(self, db: str, text: str, date: float) -> None:
        """What WhatsApp does with a new message: it gets the chat's counter as its number."""
        conn = sqlite3.connect(db)
        pk = conn.execute("SELECT MAX(Z_PK) + 1 FROM ZWAMESSAGE").fetchone()[0]
        conn.execute("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZISFROMME, ZMESSAGETYPE, ZSORT, ZCHATSESSION, "
                     "ZMESSAGEDATE, ZSTANZAID, ZTEXT) SELECT ?, 7, 1, 0, 0, ZMESSAGECOUNTER, 1, ?, ?, ? "
                     "FROM ZWACHATSESSION WHERE Z_PK=1", (pk, date, text, text))
        conn.execute("UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER=ZMESSAGECOUNTER+1, ZLASTMESSAGE=? WHERE Z_PK=1", (pk,))
        conn.execute("UPDATE Z_PRIMARYKEY SET Z_MAX=? WHERE Z_NAME='WAMessage'", (pk,))
        conn.commit()
        conn.close()

    def chat(self, db: str) -> list[str]:
        conn = sqlite3.connect(db)
        try:
            return [r[0] for r in conn.execute("SELECT ZSTANZAID FROM ZWAMESSAGE WHERE ZCHATSESSION=1 ORDER BY ZSORT")]
        finally:
            conn.close()

    def test_new_message_lands_at_the_end_of_a_converted_chat(self):
        self.to_converted()
        db = self.work.path("convert", "ChatStorage.sqlite")
        self.whatsapp_receives(db, "NEW", 900000000.0)
        self.assertEqual(self.chat(db)[-1], "NEW")

    def test_repair_order(self):
        self.to_converted()
        db = self.work.path("convert", "ChatStorage.sqlite")
        conn = sqlite3.connect(db)              # number it the way ChatHaul did before 2026-12-16
        for i, (pk,) in enumerate(conn.execute("SELECT Z_PK FROM ZWAMESSAGE ORDER BY ZMESSAGEDATE, Z_PK").fetchall()):
            conn.execute("UPDATE ZWAMESSAGE SET ZSORT=? WHERE Z_PK=?", (i + 100, pk))
        conn.execute("UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER="
                     "(SELECT COUNT(*) FROM ZWAMESSAGE m WHERE m.ZCHATSESSION=ZWACHATSESSION.Z_PK)")
        conn.commit()
        conn.close()
        self.assertFalse(business.validate_conversion(self.work, out=self.out))     # now refused before any restore
        self.whatsapp_receives(db, "NEW1", 900000000.0)
        self.whatsapp_receives(db, "NEW2", 900000100.0)
        self.assertNotEqual(self.chat(db)[-2:], ["NEW1", "NEW2"])                   # the reported fault
        shutil.copyfile(db, self.phone.cs)
        business.backup_iphone(self.work, out=self.out)

        self.assertGreater(business.repair_order(self.work, out=self.out), 0)
        before, after = sqlite3.connect(self.phone.cs), sqlite3.connect(db)
        cols = [r[1] for r in before.execute("PRAGMA table_info(ZWAMESSAGE)") if r[1] != "ZSORT"]
        sql = f"SELECT {', '.join(cols)} FROM ZWAMESSAGE ORDER BY Z_PK"
        self.assertEqual(before.execute(sql).fetchall(), after.execute(sql).fetchall())     # only the numbers changed
        before.close()
        after.close()
        self.whatsapp_receives(db, "NEW3", 900000200.0)
        self.assertEqual(self.chat(db)[-3:], ["NEW1", "NEW2", "NEW3"])

        self.assertGreater(business.repair_order(self.work, out=self.out), 0)       # can be run again
        self.run_confirmed(business.migrate, pipeline.RESTORE_PHRASE)
        self.assertEqual(len(self.phone.restored), 1)

    def test_repair_leaves_a_healthy_iphone_alone(self):
        self.prepare()
        business.backup_iphone(self.work, out=self.out)
        self.assertEqual(business.repair_order(self.work, out=self.out), 0)
        self.assertNotIn("validated", self.work.state)
        self.assertNotIn("convert", self.work.state)

    def labelled_phones(self):
        """Both phones have labels, and the iPhone has the whole history with the old, wrong numbering."""
        self.to_converted()
        db = self.work.path("convert", "ChatStorage.sqlite")
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO Z_METADATA VALUES (1, 'UUID-1', NULL)")
        conn.execute("UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER=1")
        conn.commit()
        conn.close()
        shutil.copyfile(db, self.phone.cs)
        fixtures.add_android_labels(self.work.msgstore_db)
        real_backup = device.backup
        ldb = os.path.join(self.d, "iphone-labels.sqlite")
        fixtures.make_labels(ldb, "UUID-1")

        def backup(*a, **kw):
            folder = real_backup(*a, **kw)
            with iosbackup.Backup(folder) as b:
                b.put(business.DOMAIN, "Labels.sqlite", ldb)
                b.put("CameraRollDomain", "Media/photo.jpg", ldb)
            return folder

        p = mock.patch.object(device, "backup", backup)
        p.start()
        self.addCleanup(p.stop)
        shutil.rmtree(self.work.path("ios_backup_pristine"))        # the way back is the first backup in the folder
        business.backup_iphone(self.work, out=self.out)

    def test_repair_adds_the_labels_and_keeps_the_ones_on_the_iphone(self):
        self.labelled_phones()
        self.assertGreater(business.repair_order(self.work, out=self.out), 0)
        conn = sqlite3.connect(self.work.path("convert", "Labels.sqlite"))
        got = conn.execute("SELECT l.ZNAME, l.ZCOLORID, p.ZCONTACTJID, p.ZENTITYKEY FROM ZWASMBLABEL l "
                           "JOIN Z_1PROXIES j ON j.Z_1LABELS=l.Z_PK "
                           "JOIN ZWASMBLABELEDENTITYPROXY p ON p.Z_PK=j.Z_2PROXIES").fetchall()
        self.assertEqual(sorted(r[:3] for r in got), [
            ("New leads", 3, fixtures.GROUP), ("New leads", 3, fixtures.ALICE),     # same label, other spelling
            ("Paid", 4, fixtures.ALICE)])                                           # Bob has no chat of his own
        names = [r[0] for r in conn.execute("SELECT ZNAME FROM ZWASMBLABEL ORDER BY Z_PK")]
        self.assertEqual(names, ["\u200eUnread", "New leads", "Paid", "Nobody"])
        self.assertEqual(conn.execute("SELECT Z_NAME, Z_MAX FROM Z_PRIMARYKEY").fetchall(),
                         [("WASMBLabel", 4), ("WASMBLabeledEntityProxy", 2)])
        conn.close()
        chats = sqlite3.connect(self.work.path("convert", "ChatStorage.sqlite"))
        for _n, _c, jid, key in got:
            pk = chats.execute("SELECT Z_PK FROM ZWACHATSESSION WHERE ZCONTACTJID=?", (jid,)).fetchone()[0]
            self.assertEqual(key, f"x-coredata://UUID-1/WAChatSession/p{pk}")
        chats.close()

    def test_repair_restores_only_whatsapp_business(self):
        self.labelled_phones()
        business.repair_order(self.work, out=self.out)
        sent = {}

        def restore(root, udid=None, **kw):
            with iosbackup.Backup(os.path.join(root, UDID)) as b:
                sent["domains"] = {r[0] for r in b.conn.execute("SELECT DISTINCT domain FROM Files")}
                for name in ("ChatStorage.sqlite", "Labels.sqlite"):
                    sent[name] = pipeline.files.sha256(b.blob_path(b.get(business.DOMAIN, name).file_id))
                    wal = b.get(business.DOMAIN, name + "-wal")
                    self.assertEqual(os.path.getsize(b.blob_path(wal.file_id)), 0)
        with mock.patch.object(device, "restore", restore):
            self.run_confirmed(business.migrate, pipeline.RESTORE_PHRASE)
        self.assertEqual(sent.pop("domains"), {business.DOMAIN})
        for name, digest in sent.items():
            self.assertEqual(digest, pipeline.files.sha256(self.work.path("convert", name)))
        with iosbackup.Backup(self.work.state["ios_backup"]["pristine"]) as b:      # the way back stays complete
            self.assertIsNotNone(b.get("CameraRollDomain", "Media/photo.jpg"))
        self.assertIsNone(pipeline.finished_repair(self.work))

    def test_failed_restore_can_be_tried_again_without_a_new_backup(self):
        self.labelled_phones()
        business.repair_order(self.work, out=self.out)
        with mock.patch.object(device, "restore", side_effect=RuntimeError("the device reported an error")), \
                self.assertRaises(RuntimeError):
            self.run_confirmed(business.migrate, pipeline.RESTORE_PHRASE)
        again = business.open_work(self.work.root)                  # also after ChatHaul was closed
        self.assertEqual(pipeline.finished_repair(again)["labelled"], 2)
        self.work = again
        self.run_confirmed(business.migrate, pipeline.RESTORE_PHRASE)
        self.assertEqual(len(self.phone.restored), 1)

    def test_changed_labels_are_not_restored(self):
        self.labelled_phones()
        business.repair_order(self.work, out=self.out)
        with open(self.work.path("convert", "Labels.sqlite"), "ab") as fh:
            fh.write(b"x")
        with self.assertRaisesRegex(pipeline.PipelineError, "labels changed"):
            self.run_confirmed(business.migrate, pipeline.RESTORE_PHRASE)
        self.assertEqual(self.phone.restored, [])

    def test_old_chats_join_the_ones_of_a_new_business_login(self):
        """The iPhone is logged in with another number and has its own chats: both sets must be there, in order."""
        conn = sqlite3.connect(self.phone.cs)
        conn.execute("UPDATE ZWACHATSESSION SET ZCONTACTJID='61499999999@s.whatsapp.net', ZPARTNERNAME='New customer'")
        conn.execute("UPDATE ZWAMESSAGE SET ZSTANZAID='OWN1', ZTEXT='first message of the new business'")
        conn.commit()
        conn.close()
        self.to_converted()
        self.assertTrue(business.validate_conversion(self.work, out=self.out), self.text)
        db = sqlite3.connect(self.work.path("convert", "ChatStorage.sqlite"))
        self.assertEqual(db.execute("SELECT s.ZPARTNERNAME, m.ZTEXT FROM ZWAMESSAGE m JOIN ZWACHATSESSION s "
                                    "ON s.Z_PK=m.ZCHATSESSION WHERE m.ZSTANZAID='OWN1'").fetchall(),
                         [("New customer", "first message of the new business")])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0], 3)   # plus Alice and the group
        self.assertEqual(db.execute(chatstorage.WRONG_ORDER).fetchall(), [])
        db.close()

    def test_dry_run_changes_nothing(self):
        self.prepare()
        business.backup_iphone(self.work, out=self.out)
        before = tree_hash(self.work.root)
        self.assertTrue(business.dry_run(self.work, out=self.out), self.text)
        self.assertEqual(tree_hash(self.work.root), before)
        self.assertEqual(self.phone.restored, [])

    def test_unsupported_iphone_schema_stops_before_converting(self):
        conn = sqlite3.connect(self.phone.cs)
        conn.execute("ALTER TABLE ZWAMESSAGE RENAME COLUMN ZSTANZAID TO ZOTHER")
        conn.commit()
        conn.close()
        self.prepare()
        business.backup_iphone(self.work, out=self.out)
        with self.assertRaisesRegex(business.BusinessError, "does not support"):
            business.convert(self.work, out=self.out)
        self.assertIn("ZSTANZAID", self.text)

    def test_not_enough_disk_space(self):
        # The iPhone decides, with the text pymobiledevice3 produced on a real one.
        refusal = RuntimeError("Device refused the backup: it needs more than 63085705160 bytes free at /x, host "
                               "reported 47542273152 (15543432009 more needed) (MBErrorDomain/105). The device counts …")
        with mock.patch.object(device, "backup", side_effect=refusal), \
                self.assertRaisesRegex(business.BusinessError, r"needs 63\.09 GB.*has 47\.54 GB: 15\.54 GB too little"):
            business.backup_iphone(self.work, out=self.out)
        self.assertNotIn("ios_backup", self.work.state)

    def test_storage_figures_do_not_block_a_backup(self):
        self.phone.used = 10 ** 18
        business.backup_iphone(self.work, out=self.out)

    def test_other_backup_errors_are_not_relabelled(self):
        with mock.patch.object(device, "backup", side_effect=device.DeviceError("locked")), \
                self.assertRaisesRegex(device.DeviceError, "locked"):
            business.backup_iphone(self.work, out=self.out)

    # ---- the only steps that write to a phone
    def test_migrate_needs_validation(self):
        self.to_converted()
        with self.assertRaisesRegex(business.BusinessError, "validate-conversion"):
            business.migrate(self.work, out=self.out)
        self.assertEqual(self.phone.restored, [])

    def ready(self):
        self.to_converted()
        self.assertTrue(business.validate_conversion(self.work, out=self.out))

    def test_migrate_needs_the_exact_phrase(self):
        self.ready()
        for answer in ("", "y", "yes", "restore my iphone"):
            with self.assertRaisesRegex(business.BusinessError, "not changed"):
                self.run_confirmed(business.migrate, answer)
        self.assertEqual(self.phone.restored, [])
        self.assertNotIn("inject", self.work.state)

    def test_migrate_refuses_without_a_keyboard(self):
        self.ready()
        with mock.patch.object(business.sys, "stdin", io.StringIO(business.RESTORE_PHRASE)):
            with self.assertRaisesRegex(business.BusinessError, "keyboard"):
                business.migrate(self.work, out=self.out)
        self.assertEqual(self.phone.restored, [])

    def test_migrate_refuses_an_old_backup_another_phone_or_a_broken_rollback(self):
        self.ready()
        self.work.state["ios_backup"]["taken"] = time.time() - 7 * 3600
        with self.assertRaisesRegex(business.BusinessError, "hours old"):
            self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.work.state["ios_backup"]["taken"] = time.time()
        self.phone.udid = "OTHER"
        with self.assertRaisesRegex(pipeline.PipelineError, "not the one"):
            self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.phone.udid = UDID
        pristine = self.work.state["ios_backup"]["pristine"]
        fid = iosbackup.file_id(business.DOMAIN, iosbackup.CHATSTORAGE)
        os.remove(os.path.join(pristine, fid[:2], fid))
        with self.assertRaisesRegex(pipeline.PipelineError, "no way back"):
            self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.assertEqual(self.phone.restored, [])

    def test_migrate_verify_and_rollback(self):
        self.ready()
        pristine = self.work.state["ios_backup"]["pristine"]
        untouched = tree_hash(pristine)
        self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.assertEqual(self.phone.restored, [self.work.backup_root])
        self.assertEqual(tree_hash(pristine), untouched)       # the way back survived the migration
        folder = self.work.state["ios_backup"]["folder"]
        self.assertTrue(business.verify(self.work, backup=folder, out=self.out), self.text)
        self.assertFalse(business.verify(self.work, backup=pristine, out=self.out))
        self.run_confirmed(business.rollback, business.ROLLBACK_PHRASE)
        self.assertEqual(self.phone.restored[-1], os.path.dirname(pristine))

    def test_failed_restore_can_be_retried_and_rolled_back(self):
        self.ready()
        with mock.patch.object(device, "restore", side_effect=device.DeviceError("MBErrorDomain/211")):
            with self.assertRaises(device.DeviceError):
                self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.assertNotIn("ios_restore", self.work.state)
        self.run_confirmed(business.migrate, business.RESTORE_PHRASE)
        self.run_confirmed(business.rollback, business.ROLLBACK_PHRASE)
        self.assertEqual(len(self.phone.restored), 2)


class GuardTests(Base):
    def test_regular_and_business_work_folders_do_not_mix(self):
        regular = pipeline.Work(os.path.join(self.d, "w"))
        regular.save(android_pull={"business": False})
        with self.assertRaises(business.BusinessError):
            business.open_work(regular.root)
        mine = business.open_work(os.path.join(self.d, "b"))
        self.assertEqual(pipeline._domain(pipeline.Work(mine.root)), business.DOMAIN)

    def test_generic_commands_cannot_bypass_the_checks(self):
        root = business.open_work(os.path.join(self.d, "b")).root
        with mock.patch.object(device, "restore") as restore, contextlib.redirect_stderr(io.StringIO()) as err:
            for argv in (["ios", "restore"], ["ios", "rollback"], ["migrate"], ["wizard"]):
                self.assertEqual(cli.main([*argv, "--work", root]), 1)
        restore.assert_not_called()
        self.assertIn("business migrate", err.getvalue())

    def test_regular_restore_commands_ask_first(self):
        root = os.path.join(self.d, "r")
        commands = {"ios_restore": ["ios", "restore"], "ios_rollback": ["ios", "rollback"]}
        for name, argv in commands.items():
            with self.subTest(name), mock.patch.object(pipeline, name) as stage, \
                    mock.patch.object(business.sys, "stdin") as stdin, mock.patch("builtins.input") as answer, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                phrase = business.ROLLBACK_PHRASE if name == "ios_rollback" else business.RESTORE_PHRASE
                stdin.isatty.return_value = True
                answer.return_value = "yes"
                self.assertEqual(cli.main([*argv, "--work", root]), 1)
                stdin.isatty.return_value = False
                answer.return_value = phrase
                self.assertEqual(cli.main([*argv, "--work", root]), 1)
                stage.assert_not_called()
                stdin.isatty.return_value = True
                self.assertEqual(cli.main([*argv, "--work", root]), 0)
                self.assertEqual(stage.call_args.kwargs["confirm"], phrase)
                with self.assertRaises(SystemExit):
                    cli.main([*argv, "--work", root, "--yes"])

    def test_file_names_are_not_run_as_commands_on_the_phone(self):
        name = "x$(touch pwned)`id`'\";reboot;.db.crypt14"
        if os.name == "nt":
            self.skipTest("such names cannot exist on Windows")
        write(os.path.join(self.src, "Databases", "msgstore.db.crypt14"), make_crypt14())
        write(os.path.join(self.src, "Databases", name), make_crypt14())
        sent: list[str] = []
        with mock.patch.object(adb, "require_device", return_value=adb.Device("S", "device")), \
                mock.patch.object(adb, "detect_wa_root", return_value="/sdcard/WhatsApp Business"), \
                mock.patch.object(adb, "shell", side_effect=lambda cmd, *a, **k: sent.append(cmd) or ""):
            business.validate_backup(self.src, against_phone=True, out=self.out)
        paths = [shlex.split(c.removesuffix(" 2>/dev/null")) for c in sent]
        self.assertIn(["sha256sum", f"/sdcard/WhatsApp Business/Databases/{name}"], paths)
        self.assertTrue(all(len(p) == 2 for p in paths))

    def test_media_folder_names(self):
        self.assertIn("WhatsApp Business Images", adb.media_dirs(True))
        self.assertIn("WhatsApp Images", adb.media_dirs())

    def test_key_is_not_accepted_on_the_command_line(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["business", "prepare", "--key", KEY])
        for argv in (["migrate", "--key", KEY], ["android", "decrypt", "--key", KEY],
                     ["ios", "disable-encryption", "--password", "pw"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.main([*argv, "--work", self.d])

    def test_census_counts_without_content(self):
        db = os.path.join(self.d, "m.db")
        fixtures.make_msgstore(db)
        c = msgstore.census(db)
        self.assertEqual(c["messages"], 13)                    # 14 rows minus one status update
        self.assertEqual(c["quoted_replies"], 1)
        self.assertIsNone(c["reactions"])                      # table absent, not "zero"

    def test_check_schema_warns_without_sample_rows(self):
        cs = os.path.join(self.d, "c.sqlite")
        fixtures.make_chatstorage(cs, with_existing_alice=False)
        res = validate.check_schema(cs)
        self.assertTrue(res.ok)
        self.assertEqual(len(res.warnings), 3)
        self.assertIsNotNone(chatstorage.Writer(cs))


if __name__ == "__main__":
    unittest.main()

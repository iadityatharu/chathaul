"""`chathaul business …` — WhatsApp Business from an Android backup folder to an iPhone that stays set up.

Order: inspect → validate-backup → prepare → backup-iphone → convert → validate-conversion → dry-run
→ migrate → verify (→ rollback). Only `migrate` and `rollback` write to a phone, and both stop for a
typed confirmation. Output is limited to counts, sizes and schema names: no names, numbers or messages.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import re
import shlex
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable

from . import files, pipeline
from .android import adb, crypt15, localbackup, msgstore
from .ios import backup as iosbackup
from .ios import chatstorage, device, validate
from .model import MsgKind

DOMAIN = iosbackup.WA_BUSINESS_GROUP_DOMAIN
DEFAULT_WORK = "./chathaul-work/business"
PACKAGE = "com.whatsapp.w4b"
MAX_BACKUP_AGE_H = 6
RESTORE_PHRASE = pipeline.RESTORE_PHRASE
ROLLBACK_PHRASE = pipeline.ROLLBACK_PHRASE

Log = Callable[[str], None]
Ask = Callable[[str, list[str], Log], str]      # shows the warnings, returns what the person typed


class BusinessError(pipeline.PipelineError):
    pass


class BackupTooOld(BusinessError):
    pass


class NoSpace(BusinessError):
    pass


def open_work(root: str) -> pipeline.Work:
    """A work folder permanently marked as Business, so every stage targets the Business app on the iPhone."""
    work = pipeline.Work(root)
    if work.state and not work.state.get("business"):
        raise BusinessError(f"{work.root} already belongs to a regular WhatsApp migration. "
                            "Choose another --work folder.")
    os.chmod(work.root, 0o700)          # it will hold decrypted chats
    if not work.state:
        work.save(business=True)
    return work


def _mb(n: float) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB"


def _show(res: validate.Result, out: Log) -> None:
    for key, n in res.counts.items():
        out(f"    {key.replace('_', ' ')}: {n}")
    for w in res.warnings:
        out(f"    warning: {w}")
    for e in res.errors:
        out(f"    FAILED: {e}")


# ------------------------------------------------------------------------------ Android side

def inspect(backup_dir: str, *, verify: bool = False, out: Log = print) -> localbackup.Inventory:
    inv = localbackup.scan(backup_dir, verify=verify)
    out(f"WhatsApp {'Business ' if inv.business else ''}backup, {len(inv.files)} encrypted files")
    for f in inv.files:
        key = {localbackup.APP_KEY: "WhatsApp-held key",
               localbackup.USER_KEY: "64-digit key"}.get(f.key_source or "", "unknown key")
        check = "" if f.checksum_ok is None else "  intact" if f.checksum_ok else "  no valid checksum"
        out(f"  {f.role:<9} {f.name:<46} {_mb(f.size):>9}  crypt{f.crypt}  {key}{check}")
        if f.problem:
            out(f"            problem: {f.problem}")
    groups = {f.key_group for f in inv.files if f.key_source == localbackup.APP_KEY}
    if groups:
        out(f"  Key generations in use: {len(groups)}")
    files, size = (sum(x[i] for x in inv.media.values()) for i in (0, 1))
    out(f"  Media: {files} files, {_mb(size)}")
    for name, (n, b) in inv.media.items():
        if n:
            out(f"    {name}: {n} files, {_mb(b)}")
    latest = inv.latest
    if latest is None:
        out("  No current msgstore.db found.")
    else:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(latest.mtime))
        out(f"  Latest full database: {latest.name} ({stamp}); increments newer than it: {len(inv.newer_increments)}")
        usable = latest.key_source == localbackup.USER_KEY
        out("  Can be opened by this tool: "
            + ("yes, with the 64-digit key" if usable else "NO\n  " + localbackup.CRYPT14_BLOCKED))
    return inv


def validate_backup(backup_dir: str, *, against_phone: bool = False, serial: str | None = None,
                    out: Log = print) -> bool:
    inv = inspect(backup_dir, verify=True, out=out)
    bad = [f for f in inv.files if f.problem]
    ok = bool(inv.latest) and not bad
    if against_phone:
        dev = adb.require_device(serial)
        root = adb.detect_wa_root(dev.serial, business=inv.business)
        same = differ = 0
        for f in inv.files:
            folder = os.path.basename(os.path.dirname(f.path))
            # File names come from the backup folder, so they must never be read as shell commands on the phone.
            target = shlex.quote(f"{root}/{folder}/{f.name}")
            remote = adb.shell(f"sha256sum {target} 2>/dev/null", dev.serial, check=False).split()
            match = bool(remote) and remote[0] == files.sha256(f.path)
            same += match
            differ += not match
        out(f"  Compared with the phone: {same} identical, {differ} different or no longer there")
    out("RESULT: " + ("every encrypted file is intact" if ok else f"{len(bad)} file(s) have problems"
                      if inv.latest else "no current msgstore.db in this folder"))
    return ok


def read_key(key_file: str | None) -> str:
    """For every command that needs the key. It never goes on the command line, where shell history and `ps`
    would show it."""
    if key_file:
        path = os.path.expanduser(key_file)
        if not os.path.isfile(path):
            raise BusinessError(f"Key file {path} not found")
        return crypt15.parse_key(path).hex()
    if not sys.stdin.isatty():
        raise BusinessError("Pass --key-file, or run this in a terminal to type the 64-digit key")
    return crypt15.parse_key(getpass.getpass("64-digit backup key (hidden): ")).hex()


def prepare(work: pipeline.Work, *, backup_dir: str | None, key: Callable[[], str], from_phone: bool = False,
            serial: str | None = None, contacts_vcf: str | None = None, include_media: bool = True,
            out: Log = print) -> dict:
    """Decrypt into the work folder and lay media out where `convert` expects it. The source is only read."""
    if from_phone:
        pipeline.android_pull(work, serial=serial, include_media=include_media, business=True, out=out)
        src = pipeline.newest_crypt15(work.path("android", "Databases"))
        before = files.sha256(src)
    else:
        if not backup_dir:
            raise BusinessError("Give --backup-dir, or --from-phone to copy a fresh backup over USB")
        inv = localbackup.scan(backup_dir)
        a, b = os.path.realpath(inv.root), os.path.realpath(work.root)
        if os.path.commonpath([a, b]) in (a, b):
            raise BusinessError("The work folder and the original backup must not be inside one another")
        latest = inv.latest
        if latest is None:
            raise BusinessError("No current msgstore.db in this backup")
        if latest.key_source != localbackup.USER_KEY:
            raise BusinessError(localbackup.CRYPT14_BLOCKED)
        if inv.newer_increments:
            out(f"  warning: {len(inv.newer_increments)} increment(s) are newer than the full database and cannot be "
                "read. Tap Back up once more on the phone to fold them in.")
        src, before = latest.path, files.sha256(latest.path)
        if include_media and os.path.isdir(os.path.join(inv.root, "Media")):
            dst = work.path("android", "Media")
            shutil.rmtree(dst, ignore_errors=True)
            out("→ Copying media into the work folder …")
            pipeline._clone_tree(os.path.join(inv.root, "Media"), dst)
    os.makedirs(work.android_dir, exist_ok=True)
    pipeline.android_decrypt(work, key(), crypt_file=src, out=out)
    if files.sha256(src) != before:
        raise BusinessError("The source backup changed while it was being read; run prepare again")
    conn = msgstore.open_db(work.msgstore_db)
    try:
        healthy = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        healthy = False
    finally:
        conn.close()
    if not healthy:
        raise BusinessError("The decrypted database fails SQLite's integrity check")
    census = msgstore.census(work.msgstore_db)
    stats = pipeline.load_archive(work, contacts_vcf=contacts_vcf).stats()
    out(f"  {stats['chats']} chats ({stats['groups']} groups), {stats['messages']} of {census['messages']} messages "
        f"can be migrated, {stats['media']} with media")
    # Anything built from an earlier database is now out of date.
    for stale in ("convert", "validated", "inject", "ios_restore"):
        work.state.pop(stale, None)
    work.save(prepared={"source_sha256": before, "stats": stats, "census": census,
                        "contacts_vcf": os.path.abspath(contacts_vcf) if contacts_vcf else None})
    return stats


# ------------------------------------------------------------------------------ iPhone side

@contextlib.contextmanager
def space_errors():
    """Explain the iPhone's own "not enough space" answer, which it gives before it sends any file.

    There is no estimate up front: the iPhone's storage figures do not predict the size. One iPhone that
    reported 38 GB in use asked for 123 GB, and for 63 GB shortly after.
    """
    try:
        yield
    except Exception as e:
        if "MBErrorDomain/105" not in str(e):
            raise
        sizes = re.search(r"more than (\d+) bytes free.*host reported (\d+)", str(e), re.S)
        detail = ""
        if sizes:
            need, free = int(sizes[1]), int(sizes[2])
            detail = f" It needs {_mb(need)} free and this disk has {_mb(free)}: {_mb(need - free)} too little."
        raise NoSpace(f"The iPhone refused the backup for lack of space on this computer.{detail} No files were "
                      "copied. Free up space, or use --work with a folder on an external APFS drive.") from e


def backup_iphone(work: pipeline.Work, *, udid: str | None = None, out: Log = print) -> str:
    """Read-only for the iPhone: creates a new backup in the work folder (never in Finder's own folder)."""
    info = device.info(udid)
    if info.will_encrypt:
        raise BusinessError("Encrypted backups are on for this iPhone. Untick 'Encrypt local backup' in Finder first.")
    with space_errors():
        folder = pipeline.ios_backup(work, udid=info.udid, out=out)
    _show(validate.check_schema(_source_db(work)), out)
    return folder


def _source_db(work: pipeline.Work) -> str:
    """The iPhone's Business database exactly as the current backup had it."""
    ib = work.state.get("ios_backup", {})
    db = os.path.join(ib.get("source_dir") or "", iosbackup.CHATSTORAGE)
    if not ib.get("source_dir") or not os.path.isfile(db):
        raise BusinessError("No iPhone backup yet: run `chathaul business backup-iphone`")
    if ib.get("domain") != DOMAIN:
        raise BusinessError("The iPhone backup in this work folder was not made for WhatsApp Business")
    return db


def _archive(work: pipeline.Work):
    if not work.state.get("prepared") or not os.path.isfile(work.msgstore_db):
        raise BusinessError("No decrypted backup yet: run `chathaul business prepare`")
    return pipeline.load_archive(work, contacts_vcf=work.state["prepared"].get("contacts_vcf"))


def _require_schema(work: pipeline.Work, out: Log) -> None:
    schema = validate.check_schema(_source_db(work))
    if not schema.ok:
        _show(schema, out)
        raise BusinessError("This version of WhatsApp Business stores chats in a way the converter does not support")
    for w in schema.warnings:
        out(f"  warning: {w}")


def check_backup_age(work: pipeline.Work, max_age_h: float = MAX_BACKUP_AGE_H) -> float:
    """Age in hours. A restore takes the whole iPhone back to the backup, so an old one is refused."""
    taken = work.state.get("ios_backup", {}).get("taken")
    if taken is None:
        raise BusinessError("No iPhone backup yet: run `chathaul business backup-iphone`")
    age_h = (time.time() - taken) / 3600
    if age_h > max_age_h:
        raise BackupTooOld(f"The iPhone backup is {age_h:.0f} hours old. Restoring it would undo everything that "
                           "happened on the iPhone since. Run backup-iphone, convert and validate-conversion again.")
    return age_h


def convert(work: pipeline.Work, *, include_media: bool = True, out: Log = print) -> chatstorage.ImportReport:
    archive = _archive(work)
    _require_schema(work, out)
    work.state.pop("validated", None)
    rep = pipeline.convert(work, contacts_vcf=work.state["prepared"].get("contacts_vcf"),
                           include_media=include_media, out=out)
    report_gaps(work, archive, rep, out)
    return rep


def report_gaps(work: pipeline.Work, archive, rep: chatstorage.ImportReport, out: Log) -> None:
    """Say plainly what does not make it across."""
    census = work.state["prepared"]["census"]
    kept = sum(len(c.messages) for c in archive.chats)
    placeholders = sum(m.kind is MsgKind.UNKNOWN for c in archive.chats for m in c.messages)
    out("  Not carried over:")
    out(f"    system notices, deleted messages and unreadable rows: {census['messages'] - kept}")
    out(f"    unsupported types, shown as text or a placeholder: {placeholders}")
    if rep.media_missing:
        out(f"    media whose file is not in the backup: {rep.media_missing}")
    for key, label in (("quoted_replies", "replies kept as plain messages without the quote"),
                       ("reactions", "reactions"), ("edited", "edit history"), ("polls", "polls"),
                       ("labels", "business labels"), ("call_log", "call log entries")):
        if census.get(key):
            out(f"    {label}: {census[key]}")
    out("    quick replies, catalogue and business profile: not migrated (WhatsApp keeps the profile with the account)")


def _check_conversion(work: pipeline.Work, converted: str) -> list[tuple[str, validate.Result]]:
    source = _source_db(work)
    return [("Structure", validate.check_structure(converted)),
            ("Chats already on the iPhone", validate.check_preserved(source, converted)),
            ("Chats from Android", validate.check_messages(_archive(work), converted, before=source))]


def _report(work: pipeline.Work) -> str:
    """The list of media files that goes into the backup along with the database."""
    return work.path("convert", "report.json")


def validate_conversion(work: pipeline.Work, *, out: Log = print) -> bool:
    db = work.path("convert", iosbackup.CHATSTORAGE)
    if not work.state.get("convert") or not os.path.isfile(db) or not os.path.isfile(_report(work)):
        raise BusinessError("Nothing converted yet: run `chathaul business convert`")
    results = _check_conversion(work, db)
    for title, res in results:
        out(f"  {title}: {'ok' if res.ok else 'FAILED'}")
        _show(res, out)
    ok = all(r.ok for _, r in results)
    if ok:
        work.save(validated={"sha256": files.sha256(db), "report_sha256": files.sha256(_report(work))})
    else:
        work.state.pop("validated", None)
        work.save()
    out("RESULT: " + ("conversion is complete and consistent" if ok else "do NOT migrate this conversion"))
    return ok


def repair_order(work: pipeline.Work, *, out: Log = print) -> int:
    _source_db(work)                        # says what to do when there is no Business backup yet
    check_backup_age(work)
    return pipeline.repair_order(work, add_labels=True, out=out)


def dry_run(work: pipeline.Work, *, out: Log = print) -> bool:
    """Convert a scratch copy and report. Touches neither phone, nor the iPhone backup, nor earlier results."""
    archive = _archive(work)
    _require_schema(work, out)
    source = _source_db(work)
    with tempfile.TemporaryDirectory(dir=work.root, prefix=pipeline.TMP_PREFIX) as tmp:
        for name in os.listdir(os.path.dirname(source)):
            shutil.copyfile(os.path.join(os.path.dirname(source), name), os.path.join(tmp, name))
        db = os.path.join(tmp, iosbackup.CHATSTORAGE)
        w = chatstorage.Writer(db)
        rep = w.import_archive(archive, media_root=work.media_dir)
        w.finalize()
        out(f"  would add {rep.messages_written} messages, {rep.sessions_created} new chats and "
            f"{rep.media_linked} media files; {rep.messages_skipped_duplicate} messages are already on the iPhone")
        results = _check_conversion(work, db)
        for title, res in results:
            out(f"  {title}: {'ok' if res.ok else 'FAILED'}")
            for e in res.errors:
                out(f"    {e}")
        report_gaps(work, archive, rep, out)
    ok = all(r.ok for _, r in results)
    out("RESULT: dry run " + ("passed" if ok else "FAILED") + ". Nothing was written to either phone or to the backup.")
    return ok


def confirm(phrase: str, lines: list[str], out: Log = print) -> str:
    """Returns the phrase, which is what `pipeline.ios_restore` and `ios_rollback` want to see."""
    for line in lines:
        out(line)
    if not sys.stdin.isatty():
        raise BusinessError("This step needs someone at the keyboard to confirm it")
    if input(f"Type {phrase} to continue, anything else to stop: ").strip() != phrase:
        raise BusinessError("Stopped. The iPhone was not changed.")
    return phrase


def migrate(work: pipeline.Work, *, udid: str | None = None, max_age_h: float = MAX_BACKUP_AGE_H,
            ask: Ask | None = None, out: Log = print) -> None:
    """`ask` is how the desktop app hands over the typed phrase; the default asks in the terminal."""
    db = work.path("convert", iosbackup.CHATSTORAGE)
    valid = work.state.get("validated", {})
    if not all(os.path.isfile(p) and files.sha256(p) == valid.get(k)
               for k, p in (("sha256", db), ("report_sha256", _report(work)))):
        raise BusinessError("Run `chathaul business validate-conversion` first; it must pass for this exact conversion")
    age_h = check_backup_age(work, max_age_h)
    device_id = pipeline.check_rollback_copy(work, udid=udid, out=out)
    only_app = "repaired_chats" in work.state.get("convert", {})
    phrase = (ask or confirm)(RESTORE_PHRASE, [
        "",
        "This restores WhatsApp Business only, as it was in the backup. Other apps should stay as they are, but:",
        f"  • WhatsApp Business messages from the last {age_h * 60:.0f} minutes can be lost.",
        "  • the iPhone restarts and must stay plugged in until the lock screen is back.",
        "  • Find My iPhone must be off, or the iPhone refuses the restore.",
        "  • a restore of one app has not been tested on a phone. The full backup is the way back.",
    ] if only_app else [
        "",
        "This restores a full backup to the iPhone. It is not a factory reset, but:",
        f"  • the whole iPhone goes back to how it was {age_h * 60:.0f} minutes ago. "
        "Anything newer, in ANY app, is lost.",
        "  • the iPhone restarts and must stay plugged in until the lock screen is back.",
        "  • Find My iPhone must be off, or the iPhone refuses the restore.",
        "  • your apps stay installed. ChatHaul does not ask the iPhone to download them again (untested on a phone).",
        "  • this has not been tested with WhatsApp Business on your phone models. One other user reports success.",
        "  • photos, videos and documents may show up but not open.",
    ], out)
    pipeline.require_phrase(phrase, RESTORE_PHRASE)
    pipeline.inject(work, out=out)
    res = validate.check_backup(work.state["ios_backup"]["folder"], DOMAIN)
    if not res.ok:
        _show(res, out)
        raise BusinessError("The modified backup is incomplete. Stopped before touching the iPhone.")
    pipeline.ios_restore(work, confirm=phrase, udid=device_id, only_app=only_app, out=out)
    out("Open WhatsApp Business. If anything is wrong, do not tap 'recover': run `chathaul business rollback`.")


def verify(work: pipeline.Work, *, backup: str | None = None, udid: str | None = None, out: Log = print) -> bool:
    """Compare what the iPhone holds after the migration with what was sent, from a fresh backup."""
    archive = _archive(work)
    if not backup:
        info = device.info(udid)
        out("→ Backing up the iPhone to look at the result …")
        with space_errors():
            backup = device.backup(work.path("ios_verify"), udid=info.udid)
    backup = iosbackup.find_backup_dir(backup)
    with tempfile.TemporaryDirectory(dir=work.root, prefix=pipeline.TMP_PREFIX) as tmp:
        with iosbackup.Backup(backup) as b:
            db = b.extract_chatstorage(tmp, domain=DOMAIN)
        results = [("Messages", validate.check_messages(archive, db))]
    report = work.path("convert", "report.json")
    if os.path.isfile(report):
        with open(report, encoding="utf-8") as fh:
            results.append(("Media files", validate.check_media(json.load(fh).get("media_jobs", []), backup, DOMAIN)))
    for title, res in results:
        out(f"  {title}: {'ok' if res.ok else 'FAILED'}")
        _show(res, out)
    ok = all(r.ok for _, r in results)
    out("RESULT: " + ("everything that was sent is on the iPhone" if ok else "some items are missing or different")
        + ". Whether photos and documents open can only be checked on the iPhone itself.")
    return ok


def rollback(work: pipeline.Work, *, udid: str | None = None, ask: Ask | None = None, out: Log = print) -> None:
    device_id = pipeline.check_rollback_copy(work, udid=udid, out=out)
    phrase = (ask or confirm)(ROLLBACK_PHRASE, [
        "",
        "This puts the whole iPhone back to the first backup made in this work folder.",
        "  • anything newer than that backup, in ANY app, is lost.",
        "  • the iPhone restarts and must stay plugged in. Find My iPhone must be off.",
    ], out)
    work.state.pop("validated", None)
    pipeline.ios_rollback(work, confirm=phrase, udid=device_id, out=out)
    out("Rollback sent. Open WhatsApp Business once the iPhone has restarted.")


# ------------------------------------------------------------------------------ command line

def doctor(out: Log = print) -> None:
    """Business-specific part of `chathaul doctor`. Read-only."""
    out("WhatsApp Business:")
    try:
        dev = adb.require_device()
        info = adb.shell(f"dumpsys package {PACKAGE}", dev.serial, check=False)
        version = next((x.split("=", 1)[1] for x in info.split() if x.startswith("versionName=")), None)
        out(f"  Android: {'version ' + version if version else 'not installed'}")
        root = adb.detect_wa_root(dev.serial, business=True)
        out("  Android backup: " + ("crypt15, can be opened with the 64-digit key" if adb.has_crypt15(root, dev.serial)
                                     else "crypt14 only, cannot be opened (see MIGRATION_GUIDE.md)"))
    except adb.AdbError as e:
        out(f"  Android: {e}")
    try:
        device.info()
        out(f"  Free on this disk: {_mb(pipeline.free_bytes(os.getcwd()))}. The backup size is not known yet: "
            "the iPhone gives it when backup-iphone starts, and refuses if it does not fit.")
    except device.DeviceError as e:
        out(f"  iPhone: {e}")


def add_parser(sub) -> None:
    b = sub.add_parser("business", help="WhatsApp Business: Android backup folder → iPhone") \
        .add_subparsers(dest="sub", required=True)

    def cmd(name: str, help_: str, *, work: bool = True) -> argparse.ArgumentParser:
        # No abbreviations: `--key <digits>` must fail, not become `--key-file` and be echoed as a missing file.
        p = b.add_parser(name, help=help_, allow_abbrev=False)
        if work:
            p.add_argument("--work", default=DEFAULT_WORK, help=f"work folder (default {DEFAULT_WORK})")
        return p

    p = cmd("inspect", "list what a copied backup folder contains", work=False)
    p.add_argument("--backup-dir", required=True)
    p = cmd("validate-backup", "check every encrypted file for damage (no key needed)", work=False)
    p.add_argument("--backup-dir", required=True)
    p.add_argument("--against-phone", action="store_true", help="also compare with the files on the phone")
    p.add_argument("--serial")
    p = cmd("prepare", "decrypt a crypt15 backup into the work folder")
    p.add_argument("--backup-dir")
    p.add_argument("--from-phone", action="store_true", help="copy a fresh backup over USB instead")
    p.add_argument("--serial")
    p.add_argument("--key-file", help="text file with the 64-digit key (default: ask, hidden)")
    p.add_argument("--contacts", help="contacts .vcf for names")
    p.add_argument("--no-media", action="store_true")
    cmd("backup-iphone", "back up the iPhone into the work folder").add_argument("--udid")
    cmd("convert", "build the new iPhone chat database").add_argument("--no-media", action="store_true")
    cmd("validate-conversion", "prove the converted database is complete")
    cmd("repair-order", "fix chats that show new messages in the wrong place (needs a new backup-iphone)")
    cmd("dry-run", "convert a scratch copy and report; changes nothing")
    p = cmd("migrate", "restore the converted backup to the iPhone (asks first)")
    p.add_argument("--udid")
    p.add_argument("--max-backup-age", type=float, default=MAX_BACKUP_AGE_H, metavar="HOURS")
    p = cmd("verify", "compare the iPhone with what was sent")
    p.add_argument("--udid")
    p.add_argument("--backup", help="use this iPhone backup instead of making one")
    cmd("rollback", "put the iPhone back to the untouched backup (asks first)").add_argument("--udid")


def main(args: argparse.Namespace) -> int:
    if args.sub == "inspect":
        inspect(args.backup_dir)
        return 0
    if args.sub == "validate-backup":
        return 0 if validate_backup(args.backup_dir, against_phone=args.against_phone, serial=args.serial) else 1
    work = open_work(args.work)
    with work.locked():
        return _run(work, args)


def _run(work: pipeline.Work, args: argparse.Namespace) -> int:
    if args.sub == "prepare":
        prepare(work, backup_dir=args.backup_dir, key=lambda: read_key(args.key_file), from_phone=args.from_phone,
                serial=args.serial, contacts_vcf=args.contacts, include_media=not args.no_media)
    elif args.sub == "backup-iphone":
        backup_iphone(work, udid=args.udid)
    elif args.sub == "convert":
        convert(work, include_media=not args.no_media)
    elif args.sub == "validate-conversion":
        return 0 if validate_conversion(work) else 1
    elif args.sub == "repair-order":
        repair_order(work)
    elif args.sub == "dry-run":
        return 0 if dry_run(work) else 1
    elif args.sub == "migrate":
        migrate(work, udid=args.udid, max_age_h=args.max_backup_age)
    elif args.sub == "verify":
        return 0 if verify(work, backup=args.backup, udid=args.udid) else 1
    elif args.sub == "rollback":
        rollback(work, udid=args.udid)
    return 0

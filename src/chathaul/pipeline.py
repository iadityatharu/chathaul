"""Orchestrates the end-to-end migration with resumable checkpoints.

Everything lives under one work directory:

    <work>/state.json                 what has been completed
    <work>/android/Databases/…        pulled from the phone
    <work>/android/Media/…            pulled media (optional)
    <work>/android/msgstore.db        decrypted
    <work>/ios_backup/<UDID>/…        unencrypted iPhone backup (this is what gets modified)
    <work>/ios_backup_pristine/…      untouched copy, so a failed restore can be retried
    <work>/ios_source/…               ChatStorage.sqlite exactly as the CURRENT backup had it
    <work>/convert/ChatStorage.sqlite modified WhatsApp database
    <work>/convert/report.json        import statistics + media jobs

The folder is readable by its owner only. Nothing reaches an iPhone except through `ios_restore` and
`ios_rollback`, which check the backup, the way back and the phone, and want the typed phrase.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Callable

from . import files
from .android import adb, crypt15, msgstore
from .ios import backup as iosbackup
from .ios import chatstorage, device, labels, validate
from .reporting import emit_data, progress_callback

log = logging.getLogger(__name__)
Log = Callable[[str], None]


# Every write to an iPhone and every deletion of the rollback copy needs its phrase, whoever the caller is.
RESTORE_PHRASE = "RESTORE MY IPHONE"
ROLLBACK_PHRASE = "ROLL BACK MY IPHONE"
CLEAN_PHRASE = "DELETE MY DATA"

# Everything personal a migration leaves behind. TMP_PREFIX folders only survive a crash.
DATA_DIRS = ("android", "ios_backup", "ios_backup_pristine", "ios_source", "ios_verify", "ios_part", "ios_saved",
             "convert")
DATA_FILES = ("state.json", "key.txt", "wizard.log")
TMP_PREFIX = ".chathaul-"


class PipelineError(Exception):
    pass


class NotConfirmed(PipelineError):
    pass


def require_phrase(given: str, phrase: str) -> None:
    if given != phrase:
        raise NotConfirmed(f"Not confirmed, so nothing was changed. This step needs the exact phrase: {phrase}")


class Work:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        new = not os.path.isdir(self.root)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        self.state_path = os.path.join(self.root, "state.json")
        if new or os.path.isfile(self.state_path):      # ours, so nobody else on this computer may look inside
            os.chmod(self.root, 0o700)
        self.state: dict = {}
        if os.path.isfile(self.state_path):
            with open(self.state_path, encoding="utf-8") as fh:
                self.state = json.load(fh)

    def save(self, **kw) -> None:
        self.state.update(kw)
        self.state["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        files.write_private(self.state_path, json.dumps(self.state, indent=2))

    @contextlib.contextmanager
    def locked(self):
        """Only one ChatHaul per work folder. The system drops the lock even after a crash."""
        with open(self.path(".lock"), "a+b") as fh:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise PipelineError(f"ChatHaul is already running in {self.root}. Wait for it to finish.") from e
            yield self

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    # convenience accessors
    @property
    def android_dir(self) -> str:
        return self.path("android")

    @property
    def msgstore_db(self) -> str:
        return self.path("android", "msgstore.db")

    @property
    def media_dir(self) -> str | None:
        p = self.path("android", "Media")
        return p if os.path.isdir(p) else None

    @property
    def backup_root(self) -> str:
        return self.path("ios_backup")

    @property
    def convert_dir(self) -> str:
        return self.path("convert")


# ------------------------------------------------------------------------------ stages

def android_pull(work: Work, *, serial: str | None = None, include_media: bool = True,
                 business: bool = False, out: Log = print) -> dict:
    out("→ Looking for the Android phone …")
    dev = adb.require_device(serial)
    out(f"  found {dev.model or dev.serial}")
    summary = adb.pull_whatsapp(work.android_dir, serial=dev.serial, include_media=include_media,
                                business=business, progress=lambda line: out("  " + line))
    summary["business"] = business
    contacts = adb.export_contacts(dev.serial)
    if contacts:
        files.write_private(work.path("android", "contacts.json"), json.dumps(contacts))
        out(f"  exported {len(contacts)} contact numbers for name resolution")
    else:
        out("  (could not read contacts over ADB — pass --contacts <export.vcf> later for names)")
    work.save(android_pull=summary, android_serial=dev.serial)
    return summary


def newest_crypt15(databases_dir: str) -> str:
    cands = [os.path.join(databases_dir, f) for f in os.listdir(databases_dir) if f.endswith(".crypt15")]
    if not cands:
        raise PipelineError(f"No .crypt15 file in {databases_dir}")
    # msgstore.db.crypt15 is the latest; dated files are older snapshots
    plain = [c for c in cands if os.path.basename(c) == "msgstore.db.crypt15"]
    return plain[0] if plain else max(cands, key=os.path.getmtime)


def android_decrypt(work: Work, key: str, *, crypt_file: str | None = None, out: Log = print) -> str:
    src = crypt_file or newest_crypt15(work.path("android", "Databases"))
    out(f"→ Decrypting {os.path.basename(src)} …")
    crypt15.decrypt_file(src, work.msgstore_db, key)
    size = os.path.getsize(work.msgstore_db)
    out(f"  OK → {work.msgstore_db} ({size/1e6:.1f} MB)")
    work.save(android_decrypt={"source": src, "output": work.msgstore_db})
    return work.msgstore_db


def load_archive(work: Work, *, contacts_vcf: str | None = None, include_system: bool = False,
                 skip_archived: bool = False):
    contacts: dict[str, str] = {}
    cj = work.path("android", "contacts.json")
    if os.path.isfile(cj):
        with open(cj, encoding="utf-8") as fh:
            contacts.update(json.load(fh))
    if contacts_vcf:
        contacts.update(msgstore.load_vcf(contacts_vcf))
    return msgstore.parse(work.msgstore_db, contacts=contacts, include_system=include_system,
                          skip_archived=skip_archived)


def _domain(work: Work) -> str:
    business = work.state.get("business") or work.state.get("android_pull", {}).get("business", False)
    return iosbackup.WA_BUSINESS_GROUP_DOMAIN if business else iosbackup.WA_GROUP_DOMAIN


def _check_inside_work(work: Work, folder: str) -> None:
    """Refuse to modify a backup that is not our own copy (e.g. the user's real Finder backup)."""
    if not files.inside(folder, work.root):
        raise PipelineError(
            f"{folder} is outside the work directory. ChatHaul only modifies backups it created itself "
            f"(copy the folder into {work.backup_root} if you really want to use it)."
        )


def _remove_previous_backup(work: Work) -> None:
    """A previous (possibly already modified) backup must not be incrementally updated.

    state.json may come from a copied work folder and still name the original's backup, so it is only
    believed when it names a folder directly inside this work folder's own ios_backup."""
    prev = work.state.get("ios_backup", {}).get("folder")
    if not prev or not os.path.lexists(prev):
        return
    if os.path.islink(prev) or os.path.dirname(os.path.realpath(prev)) != os.path.realpath(work.backup_root) \
            or not files.inside(work.backup_root, work.root):
        raise PipelineError(f"state.json names an iPhone backup that does not belong to this work folder ({prev}). "
                            "Nothing was deleted. Use a new --work folder.")
    shutil.rmtree(prev)


def ios_backup(work: Work, *, udid: str | None = None, out: Log = print) -> str:
    out("→ Backing up the iPhone (this can take a while; keep it unlocked and plugged in) …")
    out(f"  free disk space here: {free_bytes(work.root) / 1e9:.1f} GB "
        "(a full iPhone backup usually needs roughly the iPhone's used storage)")
    prog = progress_callback(out, "ios_backup")

    _remove_previous_backup(work)
    for stale in ("convert", "validated", "inject", "ios_restore"):        # all of it was built on the previous backup
        work.state.pop(stale, None)
    work.save()
    folder = device.backup(work.backup_root, udid=udid, progress=prog)

    # Check for WhatsApp BEFORE making the pristine copy: a copy taken while WhatsApp was not yet
    # installed can never be converted from, and it would otherwise be kept forever below.
    domain = _domain(work)
    with iosbackup.Backup(folder) as b:
        if not b.has_whatsapp(domain):
            raise PipelineError(
                "WhatsApp data is not in this backup. Install WhatsApp on the iPhone, register the SAME "
                "phone number, send one message to anyone, then run `chathaul ios backup` again."
            )
        # `pristine` below is the FIRST backup ever taken. Converting from it after a newer backup would
        # drop every message the iPhone received in between, so keep this backup's own database too.
        source_dir = work.path("ios_source")
        shutil.rmtree(source_dir, ignore_errors=True)
        b.extract_chatstorage(source_dir, domain=domain)

    # Keep the FIRST backup of this phone untouched forever: it is the rollback point.
    pristine = os.path.join(work.path("ios_backup_pristine"), os.path.basename(folder))
    if os.path.isdir(pristine):
        usable = os.path.isfile(os.path.join(pristine, "Manifest.db"))
        if usable:
            with iosbackup.Backup(pristine) as pb:
                usable = pb.has_whatsapp(domain)
        if usable:
            out(f"  keeping existing pristine copy at {pristine}")
        else:
            # Left behind by an interrupted copy or by a build that copied before checking for WhatsApp.
            shutil.rmtree(pristine, ignore_errors=True)
            _clone_tree(folder, pristine)
            out(f"  replaced an unusable pristine copy at {pristine}")
    else:
        _clone_tree(folder, pristine)
        out(f"  pristine copy saved to {pristine}")

    out(f"  OK → {folder}")
    work.save(ios_backup={"folder": folder, "pristine": pristine, "source_dir": source_dir, "domain": domain,
                          "taken": time.time()})
    return folder


def _clone_tree(src: str, dst: str) -> None:
    """Copy a directory; on macOS/APFS use clonefile (`cp -c`) so it costs ~no disk space."""
    import platform
    import subprocess

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if platform.system() == "Darwin":
        r = subprocess.run(["cp", "-Rc", src, dst], capture_output=True, text=True)
        if r.returncode == 0:
            return
        shutil.rmtree(dst, ignore_errors=True)
    try:
        shutil.copytree(src, dst)
    except OSError as e:
        # Never leave a half-copied pristine behind: a later run would trust it as the rollback point.
        shutil.rmtree(dst, ignore_errors=True)
        raise PipelineError(
            f"Could not make the pristine copy of the backup ({e.strerror or e}). On this file system the copy "
            "needs as much free space again as the backup itself; free up space or move the work folder."
        ) from e


def free_bytes(path: str) -> int:
    return shutil.disk_usage(path).free


def check_rollback_copy(work: Work, *, udid: str | None = None, out: Log = print) -> str:
    """There is a complete untouched backup, and the connected iPhone is the one it came from. Returns its UDID."""
    pristine = work.state.get("ios_backup", {}).get("pristine")
    if not pristine or not os.path.isfile(os.path.join(pristine, "Manifest.db")):
        raise PipelineError("No untouched iPhone backup in this work folder, so there would be no way back. "
                            "Back up the iPhone first.")
    _check_inside_work(work, pristine)
    out("→ Checking the untouched iPhone backup …")
    res = validate.check_backup(pristine, _domain(work))
    for w in res.warnings:
        out(f"  warning: {w}")
    if not res.ok:
        raise PipelineError("The untouched iPhone backup is incomplete, so there would be no way back: "
                            + "; ".join(res.errors))
    info = device.info(udid)
    if info.udid != os.path.basename(pristine):
        raise PipelineError("The connected iPhone is not the one this backup was made from")
    return info.udid


def check_restorable(work: Work, *, udid: str | None = None, out: Log = print) -> str:
    """Everything that must hold before the converted backup may go to an iPhone. Returns the iPhone's UDID."""
    inj = work.state.get("inject") or {}
    folder = inj.get("backup_folder")
    if not folder or not inj.get("sha256"):
        raise PipelineError("The chats are not completely in the iPhone backup. Run convert and inject again.")
    if os.path.dirname(os.path.realpath(folder)) != os.path.realpath(work.backup_root):
        raise PipelineError("The converted backup is not in this work folder's ios_backup")
    if work.state.get("business") and work.state.get("validated", {}).get("sha256") != inj["sha256"]:
        raise PipelineError("The chats in this backup are not the ones that were validated")
    domain = inj.get("domain") or _domain(work)
    res = validate.check_backup(folder, domain)
    if not res.ok:
        raise PipelineError("The converted backup is incomplete: " + "; ".join(res.errors))
    with iosbackup.Backup(folder) as b:
        entry = b.get(domain, iosbackup.CHATSTORAGE)
        if entry is None or files.sha256(b.blob_path(entry.file_id)) != inj["sha256"]:
            raise PipelineError("The chat database in the backup changed after it was put there. Run inject again.")
    device_id = check_rollback_copy(work, udid=udid, out=out)
    if os.path.basename(folder) != device_id:
        raise PipelineError("The connected iPhone is not the one this backup was made from")
    return device_id


def ios_rollback(work: Work, *, confirm: str, udid: str | None = None, system: bool = False,
                 out: Log = print) -> None:
    """Restore the untouched pre-migration backup to the iPhone."""
    require_phrase(confirm, ROLLBACK_PHRASE)
    udid = check_rollback_copy(work, udid=udid, out=out)
    pristine = work.state["ios_backup"]["pristine"]
    out(f"→ Restoring the PRISTINE backup ({pristine}) to the iPhone …")
    device.restore(os.path.dirname(pristine), udid=udid, system=system,
                   progress=progress_callback(out, "ios_rollback"))
    work.save(ios_rollback={"done": True})


def convert(work: Work, *, backup_folder: str | None = None, contacts_vcf: str | None = None,
            include_media: bool = True, include_system: bool = False, skip_archived: bool = False,
            out: Log = print) -> chatstorage.ImportReport:
    folder = backup_folder or work.state.get("ios_backup", {}).get("folder") or \
        iosbackup.find_backup_dir(work.backup_root)
    _check_inside_work(work, folder)
    domain = _domain(work)
    out("→ Reading Android database …")
    archive = load_archive(work, contacts_vcf=contacts_vcf, include_system=include_system,
                           skip_archived=skip_archived)
    st = archive.stats()
    out(f"  {st['chats']} chats ({st['groups']} groups), {st['messages']} messages, {st['media']} media")
    emit_data(out, "archive_stats", st)

    # Always start from the untouched database so a re-run (e.g. the media pass after a
    # text-only pass) rebuilds everything instead of deduplicating against our own output.
    ib = work.state.get("ios_backup", {})
    pristine = ib.get("pristine")
    for p in (pristine, ib.get("source_dir")):
        if p:
            _check_inside_work(work, p)
    work.state.pop("inject", None)          # what the backup holds is about to be out of date
    snapshot = ib.get("source_dir") if folder == ib.get("folder") and ib.get("domain") == domain else None
    if snapshot and not os.path.isfile(os.path.join(snapshot, iosbackup.CHATSTORAGE)):
        snapshot = None
    source = pristine if pristine and os.path.isfile(os.path.join(pristine, "Manifest.db")) else folder
    origin = "current" if snapshot else "pristine" if source == pristine else "iPhone"
    out(f"→ Extracting ChatStorage.sqlite from the {origin} backup …")
    os.makedirs(work.convert_dir, exist_ok=True)
    for stale in ("ChatStorage.sqlite", "ChatStorage.sqlite-wal", "ChatStorage.sqlite-shm"):
        p = os.path.join(work.convert_dir, stale)
        if os.path.exists(p):
            os.remove(p)
    if snapshot:
        for name in os.listdir(snapshot):
            if name.startswith(iosbackup.CHATSTORAGE):
                shutil.copyfile(os.path.join(snapshot, name), os.path.join(work.convert_dir, name))
        db = os.path.join(work.convert_dir, iosbackup.CHATSTORAGE)
    else:
        with iosbackup.Backup(source) as b:
            db = b.extract_chatstorage(work.convert_dir, domain=domain)

    out("→ Writing messages into ChatStorage.sqlite …")
    w = chatstorage.Writer(db)
    rep = w.import_archive(archive, media_root=work.media_dir if include_media else None,
                           include_media=include_media)
    w.finalize()
    media_note = (f"media: {rep.media_linked} linked, {rep.media_missing} missing on Android"
                  if include_media else "media: skipped (--no-media)")
    out(f"  sessions: {rep.sessions_created} new, {rep.sessions_reused} existing; "
        f"messages: {rep.messages_written} written, {rep.messages_skipped_duplicate} already present; "
        + media_note)
    files.write_private(work.path("convert", "report.json"), json.dumps(dataclasses.asdict(rep), indent=2))
    emit_data(out, "convert_report", {k: v for k, v in dataclasses.asdict(rep).items() if k != "media_jobs"})
    work.save(convert={"chatstorage": db, "backup_folder": folder, "domain": domain,
                       "messages": rep.messages_written, "media_jobs": len(rep.media_jobs)})
    return rep


def repair_order(work: Work, *, add_labels: bool = False, out: Log = print) -> int:
    """For iPhones that got their chats from a ChatHaul before 2026-12-16, which numbered messages across all chats
    instead of per chat, so new messages land among the old ones. Needs only a current iPhone backup: everything
    received since the transfer stays, and no Android phone is involved. Changes no phone; the usual inject and
    restore put the result on the iPhone. Returns the number of repaired chats; with 0 there is nothing to restore."""
    ib = work.state.get("ios_backup", {})
    source = os.path.join(ib.get("source_dir") or "", iosbackup.CHATSTORAGE)
    if not ib.get("source_dir") or not os.path.isfile(source) or ib.get("domain") != _domain(work):
        raise PipelineError("Back up the iPhone first.")
    _check_inside_work(work, ib["source_dir"])
    schema = validate.check_schema(source)
    if not schema.ok:
        raise PipelineError("This version of WhatsApp stores chats in a way ChatHaul does not support: "
                            + "; ".join(schema.errors))
    for stale in ("convert", "validated", "inject", "ios_restore"):
        work.state.pop(stale, None)
    work.save()
    out("→ Checking the order of the messages …")
    shutil.rmtree(work.convert_dir, ignore_errors=True)
    shutil.copytree(ib["source_dir"], work.convert_dir)
    db = work.path("convert", iosbackup.CHATSTORAGE)
    w = chatstorage.Writer(db)
    chats = w.renumber_sort()
    w.finalize()
    added = _merge_labels(work, db, out) if add_labels else None
    if not chats and not added:
        out("  every chat is in the right order, so there is nothing to repair")
        return 0
    errors = validate.check_structure(db).errors + validate.check_preserved(source, db).errors
    if errors:
        raise PipelineError("The repair did not pass its checks, so it cannot be restored. The iPhone was not changed. "
                            + "; ".join(errors))
    report = work.path("convert", "report.json")
    files.write_private(report, json.dumps({"media_jobs": []}))         # the media is in the backup already
    out(f"  {chats} chats put back in order; no message was added, changed or removed")
    work.save(convert={"chatstorage": db, "backup_folder": ib["folder"], "domain": ib["domain"], "messages": 0,
                       "media_jobs": 0, "repaired_chats": chats, **({"labels": added} if added else {})},
              validated={"sha256": files.sha256(db), "report_sha256": files.sha256(report)})
    return chats


def finished_repair(work: Work) -> dict | None:
    """What `repair_order` left ready to restore, so a failed restore can be tried again without a new backup."""
    conv = work.state.get("convert", {})
    folder = conv.get("backup_folder")
    restored = work.state.get("ios_restore", {}).get("repair")
    if "repaired_chats" not in conv or not work.state.get("validated") or restored:
        return None
    if not folder or not os.path.isfile(os.path.join(folder, "Manifest.db")):
        return None
    added = conv.get("labels") or {}
    return {"chats": conv["repaired_chats"], "labels": added.get("labels", 0), "labelled": added.get("assignments", 0),
            "taken": work.state.get("ios_backup", {}).get("taken")}


def _merge_labels(work: Work, db: str, out: Log) -> dict | None:
    """Put the Android phone's labels into a copy of the iPhone's label database. None if there is nothing to add."""
    wanted = msgstore.load_labels(work.msgstore_db) if os.path.isfile(work.msgstore_db) else []
    if not wanted:
        return None
    out("→ Adding the labels from the Android phone …")
    ib = work.state["ios_backup"]
    with iosbackup.Backup(ib["folder"]) as b:
        if b.get(ib["domain"], labels.LABELS) is None:
            raise PipelineError("The iPhone backup has no labels file. Open WhatsApp Business once, then try again.")
        new = b.extract_database(ib["domain"], labels.LABELS, work.convert_dir)
        with tempfile.TemporaryDirectory(dir=work.root, prefix=TMP_PREFIX) as tmp:
            old = b.extract_database(ib["domain"], labels.LABELS, tmp)
            try:
                added = labels.merge(new, db, wanted)
                problems = labels.check(new, db, old)
            except labels.LabelError as e:
                raise PipelineError(f"{e}. The iPhone was not changed.") from e
    if problems:
        raise PipelineError("The labels did not pass their checks, so they cannot be restored. The iPhone was not "
                            "changed. " + "; ".join(problems))
    out(f"  {added['labels']} labels added, {added['assignments']} chats labelled"
        + (f", {added['unmatched']} without a chat on the iPhone" if added["unmatched"] else ""))
    if not added["labels"] and not added["assignments"]:
        return None
    return {**added, "sha256": files.sha256(new)}


def _check_media_jobs(work: Work, jobs: list[dict]) -> None:
    """report.json decides which local files go into the backup, so every entry is checked first."""
    for job in jobs:
        parts = job["relative_path"].split("/")
        if parts[:2] != ["Message", "Media"] or ".." in parts or "" in parts or not job["relative_path"].isascii():
            raise PipelineError("The media list contains an unexpected target path. Run convert again.")
        if not work.media_dir or not files.inside(job["local_file"], work.media_dir):
            raise PipelineError("The media list names a file outside the copied media folder. Run convert again.")
        if not os.path.isfile(job["local_file"]):
            raise PipelineError("A media file disappeared after the conversion. Run convert again.")


def inject(work: Work, *, backup_folder: str | None = None, out: Log = print) -> None:
    folder = backup_folder or work.state.get("convert", {}).get("backup_folder") or \
        iosbackup.find_backup_dir(work.backup_root)
    _check_inside_work(work, folder)
    domain = work.state.get("convert", {}).get("domain") or _domain(work)
    rp = work.path("convert", "report.json")
    if not os.path.isfile(rp):
        raise PipelineError("Run `chathaul convert` first")
    with open(rp, encoding="utf-8") as fh:
        report = json.load(fh)
    db = work.path("convert", "ChatStorage.sqlite")
    jobs = report.get("media_jobs", [])
    _check_media_jobs(work, jobs)
    need = 200_000_000 + os.path.getsize(db)
    if not files.can_clone(work.root, folder):
        need += sum(os.path.getsize(j["local_file"]) for j in {j["relative_path"]: j for j in jobs}.values())
    if free_bytes(folder) < need:
        raise PipelineError(f"Not enough free space: this step needs {need / 1e9:.1f} GB, "
                            f"{free_bytes(folder) / 1e9:.1f} GB is free. Nothing was changed.")
    # From here until the end the backup is half-changed. Without `inject` in the state nothing will restore it.
    work.state.pop("inject", None)
    work.save()
    out("→ Adding the chats (and any media) to the iPhone backup …")
    with iosbackup.Backup(folder) as b:     # rolls back Manifest.db if anything below raises
        b.put(domain, iosbackup.CHATSTORAGE, db)
        # A restore does not delete files that are missing from the backup. Without these two, the iPhone's own old
        # -wal would stay next to the new database and SQLite would replay it. An empty -wal means "nothing to replay".
        empty = work.path("convert", "empty")
        files.write_private(empty, b"")
        for suffix in ("-wal", "-shm"):
            b.put(domain, iosbackup.CHATSTORAGE + suffix, empty)
        prog = progress_callback(out, "inject")
        for i, job in enumerate(jobs, 1):
            b.put(domain, job["relative_path"], job["local_file"],
                  mtime=int(os.path.getmtime(job["local_file"])))
            if i % 50 == 0 or i == len(jobs):
                prog(100.0 * i / len(jobs))
        if extra := work.state.get("convert", {}).get("labels"):
            labels_db = work.path("convert", labels.LABELS)
            if files.sha256(labels_db) != extra["sha256"]:
                raise PipelineError("The labels changed after they were checked. Run the repair again.")
            b.put(domain, labels.LABELS, labels_db)
            for suffix in ("-wal", "-shm"):
                b.put(domain, labels.LABELS + suffix, empty)
        b.touch_status()
    out("  OK")
    work.save(inject={"backup_folder": folder, "media": len(jobs), "domain": domain, "sha256": files.sha256(db)})


def _only_this_app(work: Work) -> str:
    """A backup with nothing but this WhatsApp's data, made from the checked one. Returns the folder to restore."""
    inj = work.state["inject"]
    domain = inj["domain"]
    root = work.path("ios_part")
    shutil.rmtree(root, ignore_errors=True)
    part = os.path.join(root, os.path.basename(inj["backup_folder"]))
    with iosbackup.Backup(inj["backup_folder"]) as b:
        n = b.copy_part(part, iosbackup.app_domains(domain))
    res = validate.check_backup(part, domain)
    if not res.ok:
        raise PipelineError("The backup with only WhatsApp in it is incomplete: " + "; ".join(res.errors))
    out_size = sum(os.path.getsize(os.path.join(d, f)) for d, _s, names in os.walk(part) for f in names)
    work.save(ios_part={"files": n, "bytes": out_size})
    return root


def ios_restore(work: Work, *, confirm: str, udid: str | None = None, system: bool = False,
                only_app: bool = False, out: Log = print) -> None:
    """The only way a converted backup reaches an iPhone. `only_app` sends this WhatsApp's data and nothing else."""
    require_phrase(confirm, RESTORE_PHRASE)
    udid = check_restorable(work, udid=udid, out=out)
    root = work.backup_root
    if only_app:
        out("→ Preparing a restore with only WhatsApp in it …")
        root = _only_this_app(work)
        out(f"  {work.state['ios_part']['bytes'] / 1e9:.1f} GB; other apps are not part of it")
    out("→ Restoring the modified backup to the iPhone …")
    out("  The phone will reboot. Do NOT unplug it until it shows the lock screen again.")
    device.restore(root, udid=udid, system=system, progress=progress_callback(out, "ios_restore"))
    out("  Restore command finished. Open WhatsApp on the iPhone once it has rebooted.")
    work.save(ios_restore={"done": True, "system": system, "repair": "repaired_chats" in work.state.get("convert", {})})
    shutil.rmtree(work.path("ios_part"), ignore_errors=True)


def clean(work: Work, *, confirm: str) -> int:
    """Delete everything personal, the rollback copy included. Keeps tools/ and engine.log. Returns bytes freed."""
    require_phrase(confirm, CLEAN_PHRASE)
    freed = 0
    leftovers = [n for n in os.listdir(work.root) if n.startswith(TMP_PREFIX)]
    for name in (*DATA_DIRS, *DATA_FILES, *leftovers):
        p = work.path(name)
        if os.path.isdir(p) and not os.path.islink(p):
            freed += adb.local_tree_bytes(p)
            shutil.rmtree(p, ignore_errors=True)
        elif os.path.lexists(p):
            os.remove(p)
    work.state = {}
    kept = [n for n in (*DATA_DIRS, *leftovers) if os.path.lexists(work.path(n))]
    if kept:
        raise PipelineError(f"Could not delete everything. Still there: {', '.join(kept)}")
    return freed


def migrate(work: Work, *, key: str, confirm: Callable[[], str], serial: str | None = None, udid: str | None = None,
            include_media: bool = True, contacts_vcf: str | None = None, system: bool = False,
            out: Log = print) -> None:
    android_pull(work, serial=serial, include_media=include_media, out=out)
    android_decrypt(work, key, out=out)
    folder = ios_backup(work, udid=udid, out=out)
    convert(work, backup_folder=folder, contacts_vcf=contacts_vcf, include_media=include_media, out=out)
    inject(work, backup_folder=folder, out=out)
    ios_restore(work, confirm=confirm(), udid=udid, system=system, out=out)

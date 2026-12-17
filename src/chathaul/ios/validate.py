"""Read-only checks on iPhone backups and ChatStorage databases.

Every result is a count or a schema name. Message text, names and numbers are compared in memory
and never returned, so a report is safe to print or paste into an issue.
"""

from __future__ import annotations

import os
import pathlib
import sqlite3
from dataclasses import dataclass, field

from ..model import Archive, MsgKind
from . import backup as iosbackup
from .chatstorage import IOS_TYPE, WRONG_ORDER, to_cocoa

# What the writer cannot work without.
REQUIRED: dict[str, set[str]] = {
    "Z_PRIMARYKEY": {"Z_ENT", "Z_NAME", "Z_MAX"},
    "ZWACHATSESSION": {"Z_PK", "ZCONTACTJID", "ZCONTACTIDENTIFIER", "ZSESSIONTYPE", "ZPARTNERNAME", "ZLASTMESSAGE",
                       "ZLASTMESSAGEDATE", "ZMESSAGECOUNTER", "ZGROUPINFO"},
    "ZWAMESSAGE": {"Z_PK", "ZCHATSESSION", "ZISFROMME", "ZMESSAGETYPE", "ZMESSAGEDATE", "ZSORT", "ZSTANZAID", "ZTEXT",
                   "ZFROMJID", "ZTOJID", "ZGROUPMEMBER", "ZMEDIAITEM", "ZFLAGS"},
    "ZWAMEDIAITEM": {"Z_PK", "ZMESSAGE", "ZMEDIALOCALPATH", "ZFILESIZE", "ZTITLE"},
    "ZWAGROUPMEMBER": {"Z_PK", "ZCHATSESSION", "ZMEMBERJID"},
    "ZWAGROUPINFO": {"Z_PK", "ZCHATSESSION"},
}
# Tables seen in regular WhatsApp; anything else is worth reporting for Business.
KNOWN_TABLES = {
    "ZWABLACKLISTITEM", "ZWACHATPROPERTIES", "ZWACHATPUSHCONFIG", "ZWACHATSESSION", "ZWAGROUPINFO", "ZWAGROUPMEMBER",
    "ZWAGROUPMEMBERSCHANGE", "ZWAMEDIAITEM", "ZWAMESSAGE", "ZWAMESSAGEDATAITEM", "ZWAMESSAGEINFO",
    "ZWAPROFILEPICTUREITEM", "ZWAPROFILEPUSHNAME", "ZWAVCARDMENTION", "ZWAZ1PAYMENTTRANSACTION", "Z_METADATA",
    "Z_MODELCACHE", "Z_PRIMARYKEY",
}
# Columns of rows that were on the iPhone already; an import must leave them alone. ZSORT is renumbered by design.
PRESERVED = ("ZCHATSESSION", "ZISFROMME", "ZMESSAGETYPE", "ZMESSAGEDATE", "ZSTANZAID", "ZTEXT", "ZMEDIAITEM",
             "ZGROUPMEMBER", "ZPUSHNAME", "ZFLAGS", "ZMESSAGEINFO", "ZPARENTMESSAGE")


@dataclass
class Result:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def expect_zero(self, key: str, n: int, message: str) -> None:
        self.counts[key] = n
        if n:
            self.errors.append(f"{n} {message}")


def _open(path: str) -> sqlite3.Connection:
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    # mode=ro still reads a -wal sibling, which an extracted iPhone database usually has
    conn = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn: sqlite3.Connection) -> dict[str, set[str]]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    return {t: {r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')} for t in names}


def check_schema(db: str) -> Result:
    """Can the writer handle this ChatStorage.sqlite, and has it real rows to copy conventions from?"""
    res = Result()
    conn = _open(db)
    try:
        tables = _tables(conn)
        for table, cols in REQUIRED.items():
            if table not in tables:
                res.errors.append(f"table {table} is missing")
            elif cols - tables[table]:
                res.errors.append(f"{table} lacks {', '.join(sorted(cols - tables[table]))}")
        unknown = sorted(t for t in tables if t.startswith("Z") and t not in KNOWN_TABLES)
        if unknown:
            res.warnings.append("tables not seen in regular WhatsApp: " + ", ".join(unknown))
        if res.errors:
            return res
        one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        res.counts = {
            "sessions": one("SELECT COUNT(*) FROM ZWACHATSESSION"),
            "messages": one("SELECT COUNT(*) FROM ZWAMESSAGE"),
            "incoming_text": one("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZISFROMME=0 AND ZMESSAGETYPE=0"),
            "outgoing": one("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZISFROMME=1"),
            "media_items": one("SELECT COUNT(*) FROM ZWAMEDIAITEM"),
        }
        entities = {r[0] for r in conn.execute("SELECT Z_NAME FROM Z_PRIMARYKEY")}
        for name in ("WAChatSession", "WAMessage", "WAMediaItem", "WAGroupMember", "WAGroupInfo"):
            if name not in entities:
                res.errors.append(f"entity {name} is missing from Z_PRIMARYKEY")
        for key, what in (("incoming_text", "received text message"), ("outgoing", "sent message"),
                          ("media_items", "media item")):
            if not res.counts[key]:
                res.warnings.append(f"no {what} on the iPhone to copy conventions from; "
                                    "values from regular WhatsApp would be used (unverified for Business)")
        return res
    finally:
        conn.close()


def check_backup(folder: str, domain: str) -> Result:
    """Is this iPhone backup complete enough to be restored? Used before relying on a rollback copy."""
    res = Result()
    missing = wrong_size = files = 0
    with iosbackup.Backup(folder) as b:
        if b.conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            res.errors.append("Manifest.db is damaged")
        if not b.has_whatsapp(domain):
            res.errors.append("the chosen WhatsApp app is not in this backup")
        for fid, blob in b.conn.execute("SELECT fileID, file FROM Files WHERE flags=1"):
            files += 1
            p = b.blob_path(fid)
            try:
                want = int(iosbackup.read_mbfile(blob).get("Size", 0)) if blob else 0
            except Exception:  # noqa: BLE001 — an unreadable plist only costs us the size comparison
                want = -1
            if not os.path.isfile(p):
                missing += want != 0
            elif want >= 0 and os.path.getsize(p) != want:
                wrong_size += 1
    for name in ("Manifest.plist", "Info.plist", "Status.plist"):
        if not os.path.isfile(os.path.join(folder, name)):
            res.errors.append(f"{name} is missing")
    res.counts["files"] = files
    res.expect_zero("missing_files", missing, "file(s) listed in the backup are missing on disk")
    res.counts["size_mismatches"] = wrong_size
    if wrong_size:      # live files can change while iOS copies them, so this alone is not proof of damage
        res.warnings.append(f"{wrong_size} file(s) differ in size from what the backup lists")
    return res


def check_preserved(before: str, after: str) -> Result:
    """Everything that was in `before` must still be in `after`, unchanged."""
    res = Result()
    a, b = _open(before), _open(after)
    try:
        cols = [c for c in PRESERVED if c in _tables(a)["ZWAMESSAGE"] and c in _tables(b)["ZWAMESSAGE"]]
        sql = f"SELECT Z_PK, {', '.join(cols)} FROM ZWAMESSAGE"
        new = {r["Z_PK"]: tuple(r) for r in b.execute(sql)}
        lost = changed = total = 0
        for r in a.execute(sql):
            total += 1
            other = new.get(r["Z_PK"])
            lost += other is None
            changed += other is not None and other != tuple(r)
        res.counts["existing_messages"] = total
        res.expect_zero("existing_lost", lost, "message(s) already on the iPhone would be lost")
        res.expect_zero("existing_changed", changed, "message(s) already on the iPhone would be altered")
        sess = "SELECT Z_PK, ZCONTACTJID FROM ZWACHATSESSION"
        kept = {tuple(r) for r in b.execute(sess)}
        res.expect_zero("existing_chats_lost", sum(tuple(r) not in kept for r in a.execute(sess)),
                        "chat(s) already on the iPhone would be lost")
        return res
    finally:
        a.close()
        b.close()


def check_structure(db: str) -> Result:
    """Core Data bookkeeping and links between rows."""
    res = Result()
    conn = _open(db)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            res.errors.append("SQLite integrity check failed")
        tables = _tables(conn)
        behind = 0
        for name, zmax in conn.execute("SELECT Z_NAME, Z_MAX FROM Z_PRIMARYKEY").fetchall():
            table = "Z" + name.upper()
            if table in tables and "Z_PK" in tables[table]:
                behind += (conn.execute(f"SELECT MAX(Z_PK) FROM {table}").fetchone()[0] or 0) > (zmax or 0)
        res.expect_zero("stale_counters", behind, "Core Data counter(s) are behind their table")
        for table, col, target in (
            ("ZWAMESSAGE", "ZCHATSESSION", "ZWACHATSESSION"), ("ZWAMESSAGE", "ZMEDIAITEM", "ZWAMEDIAITEM"),
            ("ZWAMESSAGE", "ZGROUPMEMBER", "ZWAGROUPMEMBER"), ("ZWAMEDIAITEM", "ZMESSAGE", "ZWAMESSAGE"),
            ("ZWACHATSESSION", "ZLASTMESSAGE", "ZWAMESSAGE"), ("ZWACHATSESSION", "ZGROUPINFO", "ZWAGROUPINFO"),
            ("ZWAGROUPMEMBER", "ZCHATSESSION", "ZWACHATSESSION"),
        ):
            n = conn.execute(f"SELECT COUNT(*) FROM {table} x LEFT JOIN {target} y ON y.Z_PK = x.{col} "
                             f"WHERE x.{col} IS NOT NULL AND y.Z_PK IS NULL").fetchone()[0]
            res.expect_zero(f"dangling_{table}.{col}".lower(), n, f"{table}.{col} link(s) point to a missing row")
        res.expect_zero("chats_in_wrong_order", len(conn.execute(WRONG_ORDER).fetchall()),
                        "chat(s) would show new messages in the wrong place")
        return res
    finally:
        conn.close()


DUPLICATES = ("SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM ZWAMESSAGE WHERE ZSTANZAID IS NOT NULL "
              "GROUP BY ZCHATSESSION, ZSTANZAID, ZISFROMME HAVING n > 1)")


def check_messages(archive: Archive, db: str, *, before: str | None = None) -> Result:
    """Every message of the Android archive is in `db`, in the right chat, with the right content.
    Duplicates that `before` (the untouched iPhone database) already had are not held against us."""
    res = Result()
    conn = _open(db)
    expected = missing_chat = missing = moved_time = direction = text = kind = sender = 0
    try:
        duplicates = conn.execute(DUPLICATES).fetchone()[0]
        if before:
            old = _open(before)
            duplicates = max(0, duplicates - old.execute(DUPLICATES).fetchone()[0])
            old.close()
        for chat in archive.chats:
            jids = [j for j in (chat.jid, chat.lid) if j]
            qs = ",".join("?" * len(jids))
            keys = {m.key_id for m in chat.messages}
            expected += len(keys)
            spks = [r[0] for r in conn.execute(
                f"SELECT Z_PK FROM ZWACHATSESSION WHERE ZCONTACTJID IN ({qs}) OR ZCONTACTIDENTIFIER IN ({qs})",
                jids + jids)]
            if not spks:
                missing_chat += 1
                missing += len(keys)
                continue
            rows = {r["ZSTANZAID"]: r for r in conn.execute(
                "SELECT m.ZSTANZAID, m.ZISFROMME, m.ZMESSAGEDATE, m.ZTEXT, m.ZMESSAGETYPE, g.ZMEMBERJID "
                "FROM ZWAMESSAGE m LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER "
                f"WHERE m.ZCHATSESSION IN ({','.join('?' * len(spks))})", spks)}
            seen: set[str] = set()
            for m in chat.messages:
                if m.key_id in seen:
                    continue
                seen.add(m.key_id)
                r = rows.get(m.key_id)
                if r is None:
                    missing += 1
                    continue
                # A message both phones already had keeps the iPhone's own time, so allow normal clock skew.
                moved_time += abs((r["ZMESSAGEDATE"] or 0) - to_cocoa(m.timestamp_ms)) > 120
                direction += bool(r["ZISFROMME"]) != m.from_me
                if m.kind is MsgKind.TEXT:
                    text += (r["ZTEXT"] or "") != (m.text or "")
                elif m.kind not in (MsgKind.LOCATION, MsgKind.CONTACT):     # these may fall back to text
                    kind += r["ZMESSAGETYPE"] != IOS_TYPE[m.kind]
                if chat.is_group and not m.from_me and m.sender_jid and r["ZMEMBERJID"]:
                    sender += r["ZMEMBERJID"] != m.sender_jid
    finally:
        conn.close()
    res.counts.update(expected=expected, found=expected - missing)
    res.expect_zero("missing_chats", missing_chat, "chat(s) are missing")
    res.expect_zero("missing_messages", missing, "message(s) are missing")
    res.expect_zero("duplicates", duplicates, "duplicate message(s)")
    res.expect_zero("wrong_time", moved_time, "message(s) have the wrong time")
    res.expect_zero("wrong_direction", direction, "message(s) have sent/received swapped")
    res.expect_zero("wrong_text", text, "message(s) have different text")
    res.expect_zero("wrong_type", kind, "message(s) have the wrong type")
    res.counts["different_sender_id"] = sender
    if sender:      # WhatsApp may store the same person as @lid on one phone and by number on the other
        res.warnings.append(f"{sender} group message(s) are linked to a different identifier for the sender")
    return res


def check_media(jobs: list[dict], folder: str, domain: str) -> Result:
    """Every migrated media file is present in a backup folder, with the right size."""
    res = Result()
    missing = size = 0
    with iosbackup.Backup(folder) as b:
        for job in jobs:
            e = b.get(domain, job["relative_path"])
            p = b.blob_path(e.file_id) if e else None
            if not p or not os.path.isfile(p):
                missing += 1
            elif os.path.isfile(job["local_file"]) and os.path.getsize(p) != os.path.getsize(job["local_file"]):
                size += 1
    res.counts["media_files"] = len(jobs)
    res.expect_zero("media_missing", missing, "media file(s) are missing from the backup")
    res.expect_zero("media_wrong_size", size, "media file(s) have the wrong size")
    return res

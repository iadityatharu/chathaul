"""Inventory and integrity checks for a WhatsApp / WhatsApp Business folder copied off an Android phone.

Nothing here needs a key and nothing here writes to the backup. What the header reveals without a key
(checked against 17 files from WhatsApp Business 2.26.48.77, 2026-12-15):

    varint header length | protobuf BackupPrefix | ciphertext | 16-byte GCM tag | 16-byte MD5

* BackupPrefix field 2 (with a 32-byte salt inside) = the key was issued by WhatsApp and is kept in the
  app's private storage ("crypt14"). Field 3 = the key is the user's own 64-digit key ("crypt15").
* The last 16 bytes are the MD5 of everything before them, so corruption is detectable without the key.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field

from ..files import sha256  # noqa: F401 — used by callers as localbackup.sha256
from . import crypt15

APP_KEY = "app"          # crypt14: WhatsApp-issued key, readable only by the app itself
USER_KEY = "user"        # crypt15: the user's 64-digit key
CRYPT_RE = re.compile(r"\.crypt(\d+)$")
DATED_RE = re.compile(r"^msgstore-(\d{4}-\d{2}-\d{2})\.\d+\.db\.crypt\d+$")
INCREMENT_RE = re.compile(r"^msgstore-increment-(\d+)-(\d{4}-\d{2}-\d{2})\.\d+\.db\.crypt\d+$")

CRYPT14_BLOCKED = (
    "This is a crypt14 backup. Its key was issued by WhatsApp and is stored inside the app on the Android phone, where "
    "it cannot be read without root. A 64-digit key does not open it either. The way forward is to let WhatsApp "
    "Business itself restore the backup on the Android phone, turn on End-to-end encrypted backup with a 64-digit "
    "key, and back up again: that writes msgstore.db.crypt15, which this tool can open. See MIGRATION_GUIDE.md."
)


class LocalBackupError(Exception):
    pass


@dataclass
class CryptFile:
    path: str
    name: str
    size: int
    mtime: float
    crypt: int                       # number in the extension
    role: str                        # latest | snapshot | increment | auxiliary
    key_source: str | None = None    # APP_KEY | USER_KEY | None (unreadable header)
    key_group: str | None = None     # same value = encrypted under the same key generation (salted hash, not a key)
    checksum_ok: bool | None = None  # None = not checked
    problem: str | None = None


@dataclass
class Inventory:
    root: str
    business: bool
    files: list[CryptFile] = field(default_factory=list)
    media: dict[str, tuple[int, int]] = field(default_factory=dict)   # folder -> (files, bytes)

    @property
    def databases(self) -> list[CryptFile]:
        return [f for f in self.files if f.role != "auxiliary"]

    @property
    def latest(self) -> CryptFile | None:
        """The current full database; a user-key file wins over an app-key one because it can be opened."""
        full = [f for f in self.files if f.role == "latest"]
        return max(full, key=lambda f: (f.key_source == USER_KEY, f.mtime), default=None)

    @property
    def newer_increments(self) -> list[CryptFile]:
        """Increments written after the latest full database, i.e. messages the full database lacks."""
        return [f for f in self.files if f.role == "increment" and self.latest and f.mtime > self.latest.mtime]


def find_root(path: str) -> str:
    """Accept the WhatsApp folder itself or its parent."""
    path = os.path.abspath(os.path.expanduser(path))
    for cand in (path, os.path.join(path, "WhatsApp Business"), os.path.join(path, "WhatsApp")):
        if os.path.isdir(os.path.join(cand, "Databases")):
            return cand
    raise LocalBackupError(f"No Databases folder in {path}. "
                           "Point --backup-dir at the copied 'WhatsApp Business' folder.")


def _fields(buf: bytes) -> dict[int, bytes | int]:
    """Top-level protobuf fields (last one wins)."""
    out: dict[int, bytes | int] = {}
    pos = 0
    while pos < len(buf):
        tag, pos = crypt15._read_varint(buf, pos)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            out[num], pos = crypt15._read_varint(buf, pos)
        elif wire == 2:
            n, pos = crypt15._read_varint(buf, pos)
            if pos + n > len(buf):
                raise crypt15.Crypt15Error("Truncated field")
            out[num] = buf[pos:pos + n]
            pos += n
        else:
            raise crypt15.Crypt15Error(f"Unexpected wire type {wire}")
    return out


def read_key_source(head: bytes) -> tuple[str, str]:
    """(key source, key group) from the first bytes of an encrypted backup."""
    hlen, start = crypt15._read_varint(head, 0)
    if not 0 < hlen <= 4096 or start + hlen > len(head):
        raise crypt15.Crypt15Error("Implausible header")
    # With a one-byte length a 0x01 "has feature table" flag can precede the protobuf.
    error: Exception | None = None
    for offset in (start, start + 1) if head[start:start + 1] == b"\x01" else (start,):
        try:
            f = _fields(head[offset:offset + hlen])
        except crypt15.Crypt15Error as e:
            error = e
            continue
        if isinstance(f.get(2), bytes):
            inner = _fields(f[2])                                   # type: ignore[arg-type]
            ident = b"".join(v for k, v in sorted(inner.items()) if k in (2, 3) and isinstance(v, bytes))
            return APP_KEY, hashlib.sha256(b"chathaul" + ident).hexdigest()[:8]
        if isinstance(f.get(3), bytes):
            return USER_KEY, "user"
    raise crypt15.Crypt15Error(str(error or "Header names neither a WhatsApp key nor a user key"))


def checksum_ok(path: str) -> bool:
    """True if the 16-byte trailer is the MD5 of the rest of the file."""
    size = os.path.getsize(path)
    if size <= 32:
        return False
    h = hashlib.md5(usedforsecurity=False)
    left = size - 16
    with open(path, "rb") as fh:
        while left:
            chunk = fh.read(min(1 << 20, left))
            if not chunk:
                return False
            h.update(chunk)
            left -= len(chunk)
        return fh.read(16) == h.digest()


def _role(folder: str, name: str) -> str:
    if folder != "Databases":
        return "auxiliary"
    if INCREMENT_RE.match(name):
        return "increment"
    if DATED_RE.match(name):
        return "snapshot"
    return "latest" if re.fullmatch(r"msgstore\.db\.crypt\d+", name) else "auxiliary"


def scan(path: str, *, verify: bool = False) -> Inventory:
    root = find_root(path)
    inv = Inventory(root=root, business=os.path.basename(root) == "WhatsApp Business")
    for folder in ("Databases", "Backups"):
        d = os.path.join(root, folder)
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            m = CRYPT_RE.search(name)
            p = os.path.join(d, name)
            if not m or not os.path.isfile(p):
                continue
            st = os.stat(p)
            f = CryptFile(p, name, st.st_size, st.st_mtime, int(m.group(1)), _role(folder, name))
            try:
                with open(p, "rb") as fh:
                    f.key_source, f.key_group = read_key_source(fh.read(8192))
            except crypt15.Crypt15Error as e:
                f.problem = f"unreadable header: {e}"
            if verify:
                f.checksum_ok = checksum_ok(p)
                # Only established for crypt14; a crypt15 file proves itself when it is decrypted.
                if not f.checksum_ok and f.crypt == 14:
                    f.problem = f.problem or "checksum mismatch: the file is damaged or incomplete"
            inv.files.append(f)
    media = os.path.join(root, "Media")
    for name in sorted(os.listdir(media)) if os.path.isdir(media) else []:
        d = os.path.join(media, name)
        if not os.path.isdir(d):
            continue
        n = size = 0
        for dirpath, _dirs, files in os.walk(d):
            for x in files:
                if not x.startswith("."):
                    n += 1
                    size += os.path.getsize(os.path.join(dirpath, x))
        inv.media[name] = (n, size)
    return inv

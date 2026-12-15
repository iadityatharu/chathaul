"""File-safety helpers shared by the Android and iOS sides. No project imports."""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import sys
import tempfile


def inside(path: str, root: str) -> bool:
    """Is `path` really below `root`, after following symlinks? `root` itself does not count."""
    p, r = os.path.realpath(path), os.path.realpath(root)
    try:
        return p != r and os.path.commonpath([p, r]) == r
    except ValueError:                      # different drives on Windows
        return False


def write_private(path: str, data: str | bytes) -> None:
    """Replace `path` in one step with a file only this user can read (mkstemp creates it 0600)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".chathaul-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@functools.lru_cache(maxsize=1)
def _clonefile():
    """clonefile(2): on APFS a copy that takes no extra space. None elsewhere."""
    if sys.platform != "darwin":
        return None
    import ctypes

    try:
        fn = ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True).clonefile
    except (OSError, AttributeError):       # pragma: no cover
        return None
    fn.argtypes, fn.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32], ctypes.c_int
    return fn


def copy_file(src: str, dst: str) -> bool:
    """Copy, replacing `dst` itself (never what a symlink at `dst` points to). True if it was an APFS clone."""
    if os.path.lexists(dst):
        os.remove(dst)
    fn = _clonefile()
    if fn and fn(os.fsencode(os.path.realpath(src)), os.fsencode(dst), 0) == 0:
        return True
    shutil.copyfile(src, dst)
    return False


def can_clone(src_dir: str, dst_dir: str) -> bool:
    """Do copies from `src_dir` to `dst_dir` cost no space? Tried with a small file."""
    with tempfile.TemporaryDirectory(dir=src_dir, prefix=".chathaul-") as a, \
            tempfile.TemporaryDirectory(dir=dst_dir, prefix=".chathaul-") as b:
        src = os.path.join(a, "x")
        with open(src, "wb") as fh:
            fh.write(b"x")
        return copy_file(src, os.path.join(b, "x"))

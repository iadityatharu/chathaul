"""Find the key someone meant when the one they typed has a small mistake.

Every guess is tried on the start of the person's own backup, and a match needs the 16 bytes every SQLite file
begins with, so a wrong guess cannot pass by chance. The real decryption then authenticates the whole file. Only
near misses of the typed key are tried; a different or forgotten key cannot be found this way.

The key and the corrections are never logged.
"""

from __future__ import annotations

import itertools
import math
import os
import re
import time
import unicodedata
import zlib
from collections.abc import Iterator
from dataclasses import dataclass

from . import crypt15

HEX = "0123456789abcdef"
SHORTEST, LONGEST, MOST_BAD = 62, 72, 8       # gui/src/steps/Android.tsx uses the same limits
TIME_LIMIT_S = 45.0
_HEAD = 4096

# Characters that cannot be in a key -> what they were probably meant to be, likeliest first.
LOOKALIKE = {
    "o": "0", "q": "90", "i": "1", "l": "1", "|": "1", "!": "1", "j": "1", "z": "27", "s": "58", "g": "96", "t": "7f",
    "y": "47", "h": "b6", "p": "9", "r": "f", "n": "a", "u": "0", "v": "", "k": "", "m": "", "w": "", "x": "",
    "&": "8", "$": "5", "@": "a", "о": "0", "а": "a", "с": "c", "е": "e", "в": "8b", "б": "6", "з": "3", "ь": "b",
}
# Valid characters that are easily taken for each other.
CONFUSED = {"8": "b36", "b": "86d", "0": "d8c6", "d": "0b", "6": "b850", "5": "6", "1": "74", "7": "1", "c": "e0",
            "e": "c", "3": "8", "9": "4", "4": "9", "a": "4", "f": "e7"}


@dataclass
class Correction:
    position: int           # counted from 1, without spaces
    typed: str              # "" if a character was left out
    actual: str             # "" if there was one too many


@dataclass
class Match:
    key_hex: str
    corrections: list[Correction]


def normalise(text: str) -> str:
    """Drop separators and invisible characters; full-width digits and the like become plain ones."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[\s\-:.,;'\"_]", "", text)
    return "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Cc"))


def worth_trying(text: str) -> bool:
    s = normalise(text)
    return SHORTEST <= len(s) <= LONGEST and sum(c not in HEX for c in s) <= MOST_BAD


class _Probe:
    """Does a key open this backup? Looks at the first bytes only."""

    def __init__(self, src: str):
        with open(src, "rb") as fh:
            data = fh.read(_HEAD * 2)
        header = crypt15.parse_header(data)
        self.ivs = header.iv_candidates
        self.start = data[header.payload_offset:][:-crypt15.GCM_TAG_LEN][:_HEAD]

    def __call__(self, key_hex: str) -> bool:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        aes = algorithms.AES(crypt15.derive_aes_key(bytes.fromhex(key_hex)))
        for iv in self.ivs:
            plain = Cipher(aes, modes.GCM(iv)).decryptor().update(self.start)
            if plain.startswith(crypt15.SQLITE_MAGIC):
                return True
            if plain[:1] == b"\x78":
                try:
                    if zlib.decompressobj().decompress(plain, 64).startswith(crypt15.SQLITE_MAGIC):
                        return True
                except zlib.error:
                    pass
        return False


def _shapes(s: str) -> Iterator[str]:
    """Bring it to 64 characters: take out a run that is too much, or leave '?' where something is missing."""
    extra = len(s) - 64
    if extra > 0:
        for i in range(65):
            yield s[:i] + s[i + extra:]
    else:
        for i in range(len(s) + 1 if extra else 1):
            yield s[:i] + "?" * -extra + s[i:]


def _fill(shape: str, *, lookalikes: bool) -> Iterator[str]:
    """Replace what cannot be part of a key, by its lookalikes or by everything possible."""
    spots = [i for i, c in enumerate(shape) if c not in HEX]
    options = [(LOOKALIKE.get(shape[i]) if lookalikes else None) or HEX for i in spots]
    if math.prod(len(o) for o in options) > 70_000:
        return
    chars = list(shape)
    for combo in itertools.product(*options):
        for i, c in zip(spots, combo, strict=True):
            chars[i] = c
        yield "".join(chars)


def _slips(k: str) -> Iterator[str]:
    """One wrong character, two neighbours swapped, or two characters misread."""
    likely = [(i, c) for i, old in enumerate(k) for c in CONFUSED.get(old, "")]
    for i, c in likely:
        yield k[:i] + c + k[i + 1:]
    for i in range(63):
        yield k[:i] + k[i + 1] + k[i] + k[i + 2:]
    for i in range(64):
        for c in HEX:
            yield k[:i] + c + k[i + 1:]
    for (i, a), (j, b) in itertools.combinations(likely, 2):
        if i != j:
            yield k[:i] + a + k[i + 1:j] + b + k[j + 1:]


def _guesses(s: str) -> Iterator[str]:
    shapes = list(dict.fromkeys(_shapes(s)))
    for lookalikes in (True, False):
        for shape in shapes:
            yield from _fill(shape, lookalikes=lookalikes)
    if len(s) == 64:
        for base in itertools.islice(_fill(s, lookalikes=True), 16):
            yield from _slips(base)


def find(text: str, src: str | os.PathLike) -> Match | None:
    """The key that opens `src`, if what was typed is close enough to it."""
    if not worth_trying(text):
        return None
    typed = normalise(text)
    opens = _Probe(os.fspath(src))
    deadline = time.monotonic() + TIME_LIMIT_S
    tried: set[str] = set()
    for guess in _guesses(typed):
        if guess in tried:
            continue
        tried.add(guess)
        if opens(guess):
            return Match(guess, _compare(typed, guess))
        if time.monotonic() > deadline:
            break
    return None


def _compare(typed: str, actual: str) -> list[Correction]:
    if len(typed) == len(actual):
        return [Correction(i, a, b) for i, (a, b) in enumerate(zip(typed, actual, strict=True), 1) if a != b]
    gap = abs(len(typed) - len(actual))
    i = next((i for i, (a, b) in enumerate(zip(typed, actual, strict=False)) if a != b), min(len(typed), len(actual)))
    if len(typed) > len(actual):
        return [Correction(i + 1, typed[i:i + gap], "")]
    return [Correction(i + 1, "", actual[i:i + gap])]

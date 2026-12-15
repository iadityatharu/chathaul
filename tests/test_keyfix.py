"""Correcting a mistyped key, proven against an encrypted backup."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from chathaul.android import crypt15, keyfix  # noqa: E402

KEY = "3f0a91c7d25be8460b1f7a3c9e54d8026ac1f39b70e5824d1c6f0ab39d7e5821"


def put(i: int, c: str, key: str = KEY) -> str:
    return key[:i] + c + key[i + 1:]


class KeyFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "msgstore.db.crypt15")
        self.write()

    def write(self, **kw) -> None:
        with open(self.src, "wb") as fh:
            fh.write(crypt15.encrypt_bytes(crypt15.SQLITE_MAGIC + os.urandom(200_000), KEY, **kw))

    def test_correct_key_is_left_alone(self):
        for text in (KEY, KEY.upper(), " ".join(KEY[i:i + 4] for i in range(0, 64, 4)), KEY[:30] + "\u200b\n" + KEY[30:]):
            self.assertEqual(keyfix.find(text, self.src), keyfix.Match(KEY, []))

    def test_small_mistakes_are_corrected(self):
        self.assertEqual((KEY[2], KEY[5], KEY[10]), ("0", "1", "5"))
        swapped = KEY[:20] + KEY[21] + KEY[20] + KEY[22:]
        cases = {
            "letter O": put(2, "O"), "letter l": put(5, "l"), "letter S": put(10, "S"),
            "three lookalikes": put(2, "O", put(5, "I", put(10, "s"))),
            "unreadable": put(7, "?", put(40, "?")), "unlikely letter": put(7, "x"),
            "another valid character": put(33, "0" if KEY[33] != "0" else "f"),
            "two misread": put(12, "b", put(62, "7")) if KEY[12] in "86d" else put(13, "b", put(63, "7")),
            "lookalike and a wrong one": put(2, "o", put(33, "0" if KEY[33] != "0" else "f")),
            "swapped": swapped, "one missing": KEY[:17] + KEY[18:], "two missing": KEY[:50] + KEY[52:],
            "last missing": KEY[:-1], "one extra": KEY[:9] + "e" + KEY[9:], "group twice": KEY[:8] + KEY[4:8] + KEY[8:],
            "extra lookalike": KEY[:9] + "O" + KEY[9:],
        }
        for compress in (True, False):
            self.write(compress=compress)
            for name, typed in cases.items():
                with self.subTest(name, compress=compress):
                    match = keyfix.find(typed, self.src)
                    self.assertIsNotNone(match)
                    self.assertEqual(match.key_hex, KEY)
                    self.assertTrue(match.corrections)

    def test_corrections_are_described(self):
        self.assertEqual(keyfix.find(put(2, "O"), self.src).corrections, [keyfix.Correction(3, "o", "0")])
        self.assertEqual(keyfix.find(KEY[:-1], self.src).corrections, [keyfix.Correction(64, "", KEY[-1])])
        self.assertEqual(keyfix.find(KEY + "a", self.src).corrections, [keyfix.Correction(65, "a", "")])

    def test_a_different_key_is_not_found_and_does_not_take_long(self):
        start = time.monotonic()
        for wrong in ("f" * 64, KEY[::-1], "hello", "", KEY[:40], "z" * 64):
            self.assertIsNone(keyfix.find(wrong, self.src))
        self.assertLess(time.monotonic() - start, 20)


if __name__ == "__main__":
    unittest.main()

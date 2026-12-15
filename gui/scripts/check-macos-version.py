"""Fail if anything PyInstaller bundled needs a newer macOS than we promise.

pip picks libraries for the Mac that builds the app, so without this a build on a new macOS could silently stop
working on older ones. Usage: check-macos-version.py <PyInstaller work folder> <major version>
"""

import ast
import glob
import re
import subprocess
import sys

# "version" alone also names the linker's version, so it only counts inside the older load command.
NEEDS = re.compile(r"(?:\bminos|LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version) (\d+)")

work, limit = sys.argv[1], int(sys.argv[2])
files = set()
for toc in glob.glob(f"{work}/PKG-*.toc"):
    with open(toc, encoding="utf-8") as fh:
        text = fh.read()
    for kind in ("BINARY", "EXTENSION"):
        for m in re.finditer(r"\((?:'[^']*'|\"[^\"]*\"),\s*('[^']*'|\"[^\"]*\"),\s*'" + kind + r"'\)", text):
            files.add(ast.literal_eval(m.group(1)))
if not files:
    sys.exit("   FAILED: no bundled libraries found to check")
bad = []
for f in sorted(files):
    out = subprocess.run(["/usr/bin/vtool", "-show-build", f], capture_output=True, text=True).stdout
    bad += [f"{v} needed by {f}" for v in NEEDS.findall(out) if int(v) > limit]
if bad:
    sys.exit("   FAILED: macOS " + "\n   macOS ".join(bad))
print(f"   {len(files)} libraries: ok")

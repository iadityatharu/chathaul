"""Put Google's adb into src-tauri/platform-tools/, from where it is bundled into the app.

The official, unmodified platform-tools package is downloaded from Google and must match the SHA-256 below. Only adb,
the two libraries it needs on Windows, and the licence notices are kept. Usage: fetch-adb.py [darwin|win|linux]

To update: take the newest version under `android-sdk-license` (the others are previews) from
https://dl.google.com/android/repository/repository2-3.xml, compare the SHA-1 given there, then change all pins.
"""

import hashlib
import io
import os
import shutil
import sys
import urllib.request
import zipfile

VERSION = "37.0.3"
SHA256 = {
    "darwin": "df21339b9371fef9b19264404338dc686f59a88a1dce634b963da344909001d6",
    "win": "89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d",
    "linux": "214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1",
}
PROGRAM_SHA256 = {        # of adb itself, to recognise the copy that is already there
    "darwin": "a1c4253c2f7336dd3e600689aef1c451ca0c74a614ea8495a79058fcd7299de3",
    "win": "bae5ce98846b19caa74a34900850caa8b21d01976932b2ad83baeb5de5651aee",
    "linux": "7c8042370cb04ad0f6ead179174d8cc52f119ffbcafdefe6db9a4db49b731f95",
}
FILES = {
    "darwin": ["adb"],
    "win": ["adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"],
    "linux": ["adb"],
}
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src-tauri", "platform-tools")

system = sys.argv[1] if len(sys.argv) > 1 else {"darwin": "darwin", "win32": "win"}.get(sys.platform, "linux")
wanted = [*FILES[system], "NOTICE.txt", "source.properties"]
try:
    with open(os.path.join(OUT, FILES[system][0]), "rb") as fh:
        current = hashlib.sha256(fh.read()).hexdigest() == PROGRAM_SHA256[system]
except OSError:
    current = False
if current and sorted(os.listdir(OUT)) == sorted(wanted):
    print(f"adb {VERSION} is already there")
    sys.exit()

url = f"https://dl.google.com/android/repository/platform-tools_r{VERSION}-{system}.zip"
print(f"Downloading adb {VERSION} from Google …")
context = None
try:                                    # some Python builds do not know where the system keeps its certificates
    import ssl

    import certifi
    context = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    pass
with urllib.request.urlopen(url, timeout=120, context=context) as r:
    data = r.read()
if hashlib.sha256(data).hexdigest() != SHA256[system]:
    sys.exit(f"FAILED: {url} is not the file that was checked. Nothing was installed.")

shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(OUT)
with zipfile.ZipFile(io.BytesIO(data)) as z:
    for name in wanted:
        target = os.path.join(OUT, name)
        with open(target, "wb") as fh:
            fh.write(z.read(f"platform-tools/{name}"))
        os.chmod(target, 0o755 if name in FILES[system] else 0o644)
print(f"adb {VERSION} → src-tauri/platform-tools")

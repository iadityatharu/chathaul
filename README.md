# ChatHaul

**Free, open-source WhatsApp migration from Android to iPhone — chats, groups and media, without factory-resetting the iPhone.**

The paid tools (Dr.Fone, MobileTrans, Mutsapper, Wazzap Migrator…) all do the same thing under the hood: decrypt the Android database, rewrite it into WhatsApp-for-iOS's `ChatStorage.sqlite`, slip it into an iPhone backup and restore that backup. Every one of those steps can be done with open-source software. ChatHaul is that pipeline, automated, GPL-licensed, and free forever.

> **Status: alpha — text migration works on real devices; media does not yet.** Tested 2026-09-22 on Samsung Galaxy Z Fold4 (Android) → iPhone 13 (iOS 27.2): all 57,816 messages across 192 chats and groups restored and open correctly in WhatsApp. Media (photos, videos, voice notes) imported as placeholders that didn't open in that test; a likely cause (directory permissions in the backup manifest) has since been fixed in code but **not yet re-tested on a device** — see DESIGN.md §7. If you run the media pass, please report the result in an issue. **Always keep your Android backup.**

ChatHaul is a modified version of an earlier GPL-3 project. Copyright and credits are in `NOTICE`.

## Which phones work

There is no list of allowed models. ChatHaul talks to every phone through Google's and Apple's standard USB services and reads
the layout of each database instead of assuming it. If something it needs is missing, it stops before changing the iPhone.

| | Needs | Not possible |
|---|---|---|
| Android, any brand | A current WhatsApp with an end-to-end encrypted backup (64-digit key), USB debugging | crypt14 backups; phones where a company policy blocks USB debugging |
| iPhone, any model | A current WhatsApp, signed in with the same number; unencrypted computer backups | iPhones whose company policy forces encrypted backups |

**Actually tested with a full transfer: one pair**, Galaxy Z Fold4 → iPhone 13 (iOS 27.2), regular WhatsApp, text only. Other
models are expected to work but are untested. Second copies of WhatsApp (Dual Messenger, Dual apps, work profiles) are tried
only when the main one is absent, and many phones do not let a computer read them.

## Which computers work

| | Versions | Status |
|---|---|---|
| Mac, Apple silicon | macOS 12 or newer | built and opened on an M2 |
| Mac, Intel | macOS 12 or newer | libraries checked, never built or run |
| Windows, 64-bit | Windows 10 and 11 | libraries checked, never built or run |

Not supported: macOS 11 and older, Windows 8.1 and older, 32-bit Windows. There is no separate version for Windows on ARM; the
normal one may run there through Windows' own emulation (untested).

## How it works

```
Android phone ─adb pull─▶ msgstore.db.crypt15 + Media/   (no root needed)
                            │  your 64-digit backup key
                            ▼
                        msgstore.db ──parse──▶ neutral model ──write──▶ ChatStorage.sqlite
                                                                             │
iPhone ─backup─▶ unencrypted backup folder ─────────────── inject ◀──────────┘
                                                              │
iPhone ◀─────────────────────────── restore modified backup ──┘
```

1. On Android, WhatsApp's end-to-end encrypted backup gives you a **64-digit key**. With it, the local `msgstore.db.crypt15` decrypts without root.
2. On the iPhone, WhatsApp is installed and registered with the **same phone number**. A normal (unencrypted) backup of the iPhone is taken.
3. ChatHaul converts the Android messages into WhatsApp-for-iOS's Core Data database inside that backup, adds the media files, and restores the backup. WhatsApp on the iPhone opens with your history.

The official free path, Apple's *Move to iOS*, also works but requires a **factory-reset** iPhone. ChatHaul is for everyone who already set the iPhone up.

## Requirements

* Desktop app: nothing to install for Android or on a Mac; it comes with its own engine and `adb`.
* Terminal version only: Python 3.10+ and [Android platform-tools](https://developer.android.com/tools/releases/platform-tools) (`adb`) on your PATH
* USB debugging enabled on the Android phone
* iPhone: WhatsApp installed and activated with the same number; **"Encrypt local backup" turned off**;
  **Find My iPhone turned off** while restoring (Apple refuses the restore otherwise; turn it back on afterwards)
* Windows only: Apple Devices from the Microsoft Store (or iTunes) for the iPhone USB driver. Linux: `usbmuxd`. macOS: nothing extra.

## Desktop app

A guided app (Tauri + React shell around the same engine) lives in [`gui/`](gui/). It walks
through the five steps, watches for both phones, shows progress, and only stops when a tap on a
phone is needed. Build it with `bash build-app.sh` (Rust + Node 20 required) or run it in dev mode
with `bash build-app.sh dev`; installers for macOS, Windows and Linux are produced by the release
workflow on every `v*` tag. Status: it builds, opens and boots the engine on macOS (23 Sept 2026),
and its Android and iPhone steps have run with real phones (23 Sept 2026); the final restore
step through the app has not yet — the terminal wizard is the path verified end to end.
See [`gui/README.md`](gui/README.md).

### What it looks like

<table>
  <tr>
    <td width="50%"><img src="docs/img/start.png" alt="Start screen: three readiness checks and a Begin button" width="100%"></td>
    <td width="50%"><img src="docs/img/android-key.png" alt="Android screen: phone detected, 64-digit key field, folded instructions" width="100%"></td>
  </tr>
  <tr>
    <td><img src="docs/img/android-fetched.png" alt="Android screen after decrypting: chat, group, message and media counts" width="100%"></td>
    <td><img src="docs/img/iphone-backup.png" alt="iPhone screen while the backup runs, progress in the rail and the bar" width="100%"></td>
  </tr>
  <tr>
    <td><img src="docs/img/transfer.png" alt="Transfer screen: Find My iPhone warning and confirmation before moving the chats" width="100%"></td>
    <td><img src="docs/img/done.png" alt="Done screen: turn Find My back on, grant Contacts access, delete ChatHaul's copies" width="100%"></td>
  </tr>
</table>

Rendered from the app's built-in mock engine (`cd gui && npm run screenshots`), so the phone
names, chat names and counts are invented; the layout and copy are the real app. A dark-scheme
version follows the system setting ([example](docs/img/start-dark.png)).

## Quick start in the terminal (no setup knowledge needed)

Download/unzip, open a terminal in the folder, and run **one command**:

```bash
./start.sh          # macOS / Linux
start.bat           # Windows (install Apple Devices from the Microsoft Store first, for the USB driver)
```

It needs [uv](https://docs.astral.sh/uv/) and Google's [platform-tools](https://developer.android.com/tools/releases/platform-tools)
(adb) and tells you if either is missing; it never downloads and runs a script. It puts Python and the packages into the
folder, in exact versions with checked hashes, then launches `chathaul wizard`, which does everything automatically and only stops when you must tap
something on a phone (allow USB debugging, copy the 64-digit key, tap Trust, …). Ctrl-C and
re-run any time; it resumes where it stopped. A log without chat names lands in `chathaul-work/wizard.log`.

## Manual usage

```bash
./start.sh --setup-only             # then: source .venv/bin/activate
chathaul doctor                     # checks adb, pymobiledevice3, connected devices
```

Do not `pip install chathaul`: that name on PyPI belongs to an unrelated project.

The one-shot command. It asks for the key (hidden) and for a typed confirmation before the iPhone is changed:

```bash
chathaul migrate
```

Or step by step (each step is resumable; everything lands in `./chathaul-work/`):

```bash
chathaul android pull                  # Databases/ + Media/ over ADB
chathaul android decrypt               # asks for the key -> msgstore.db
chathaul android inspect               # sanity check: chats & message counts
chathaul ios backup                    # full unencrypted iPhone backup
chathaul convert [--contacts my.vcf]   # write chats into the backup's ChatStorage.sqlite
chathaul inject                        # ChatStorage.sqlite + media into the backup
chathaul ios restore [--system]        # push it back to the iPhone (it will reboot)
chathaul ios rollback                  # undo: restore the untouched pre-migration backup
```

Step-by-step instructions for non-technical users, including how to find the 64-digit key, are in [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

## Project layout

```
src/chathaul/
  model.py              platform-neutral Chat / Message / Media dataclasses
  android/adb.py        find device, pull WhatsApp folder, export contacts
  android/crypt15.py    .crypt15 decryption (HKDF + AES-256-GCM + zlib), no external tool
  android/msgstore.py   new-schema msgstore.db parser, LID -> phone mapping
  ios/backup.py         Manifest.db reader/writer, MBFile blobs, media injection
  ios/chatstorage.py    ChatStorage.sqlite writer (Core Data via plain SQL)
  ios/device.py         pymobiledevice3 wrapper (backup / restore / encryption)
  pipeline.py           resumable stages + `migrate`
  wizard.py             guided interactive terminal session (polls devices, resumes, logs)
  serve.py              JSON-lines engine for the desktop app (`chathaul serve`)
  reporting.py          structured log/progress shared by CLI, wizard and GUI
  cli.py
gui/                    Tauri 2 + React desktop app (engine runs as a sidecar)
start.sh / start.bat    terminal launchers (Python 3.12 + hash-checked packages, no admin)
build-app.sh            build or dev-run the desktop app
start-ui.sh             macOS: build the desktop app if needed, then open it
tests/                  synthetic fixtures + 140 tests, no devices required
DESIGN.md               architecture, schema mapping, risks, roadmap
```

Run the tests: `python -m unittest discover tests` (or `pytest`).

## Roadmap

- [x] Engine: decrypt, parse, convert, inject
- [x] **Text + group chats migrate on real devices** (verified 2026-09-22)
- [ ] **Media files open on the iPhone** — bubbles render but files show as missing; help wanted (DESIGN.md §7 item 1)
- [ ] Replies/quotes, reactions, edited messages
- [ ] Group event messages (joined/left/subject changed)
- [ ] WhatsApp Business
- [ ] Legacy (pre-2022) Android schema
- [x] Desktop GUI (Tauri shell around this engine) — builds, opens and boots the engine on macOS; not yet run with phones
- [ ] iOS → Android (the model layer is already direction-agnostic)

## Prior art and thanks

ChatHaul stands on years of reverse-engineering by others: [wa-crypt-tools](https://github.com/ElDavoo/wa-crypt-tools) (crypt15 format), [watoi](https://github.com/residentsummer/watoi) and [mwatoi](https://github.com/mukulkadel/mwatoi) (ChatStorage import), [WhatsApp-Chat-Exporter](https://github.com/KnugiHK/WhatsApp-Chat-Exporter) (both schemas), [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (iOS backup protocol), and the forensic community's schema documentation.

## Licence

GPL-3.0-or-later. That is deliberate: anyone may use, study and improve ChatHaul, and nobody may take it closed-source and sell it back to you.

WhatsApp is a trademark of Meta Platforms, Inc. This project is not affiliated with or endorsed by Meta or Apple.

# Audit: can WaBridge move WhatsApp Business?

> Written when this project was still called WaBridge; names and paths are as they were then.

Audited 2026-12-15 at commit `f7e1576`, by reading all engine code and checking the connected phones and the copied
backup. Nothing was written to either phone. File references are to the engine in `src/wabridge/`.

## Verified environment

| Item | Value | How |
|---|---|---|
| Samsung | SM-S911B, Android 17, WhatsApp Business 2.26.48.77 | `adb shell getprop`, `dumpsys package` |
| iPhone | iPhone18,3, iOS 27.2.1, encrypted backups off | `ideviceinfo`, pymobiledevice3 |
| iPhone apps | WhatsApp Business **and regular WhatsApp**, both 26.48.76 | `ideviceinstaller list` |
| iPhone storage used | 38.4 GB | `com.apple.disk_usage` |
| Mac free space | about 21 GB | `df` |
| Android backup | 17 encrypted files, all crypt14; 2.3 GB media | `wabridge business validate-backup` |
| Backup integrity | 17 of 17 intact and identical to the files on the phone | MD5 trailer, SHA-256 over adb |

## How it works

1. `android/adb.py` copies the WhatsApp folder over USB.
2. `android/crypt15.py` decrypts `msgstore.db.crypt15` with the user's 64-digit key.
3. `android/msgstore.py` parses it into the neutral model in `model.py`.
4. `ios/device.py` makes an unencrypted full iPhone backup through pymobiledevice3.
5. `ios/chatstorage.py` adds the messages to the `ChatStorage.sqlite` taken from that backup, using plain SQL.
6. `ios/backup.py` puts the database and media back into the backup; `device.py` restores it.

| Topic | Finding |
|---|---|
| Encryption formats | crypt15 only. crypt14 is deliberately unsupported (`DESIGN.md` §2) |
| Android schema | Current one (`message`, `chat`, `jid`). The pre-2022 schema is refused |
| iOS schema | Read from the database itself; conventions are copied from existing rows |
| Media | Files are added, but **do not open on the iPhone** in the only real test (`DESIGN.md` §7) |
| Restore | Full-device restore. Worked on an iPhone 13 with iOS 27.2. Not tested on iPhone18,3 or 27.2.1 |
| Dependencies | `cryptography`, `pymobiledevice3` (11.77.0 installed; the project was proven with 11.16.3), `adb` |

## Hardcoded identifiers

`com.whatsapp.w4b` and `AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared` were present but never tested. The wizard
and the desktop app always use regular WhatsApp. The iOS domain name is still **unconfirmed** on this iPhone, because
confirming it needs a backup.

## Problems found and fixed

| # | Problem | Consequence | Fix |
|---|---|---|---|
| 1 | Only a USB pull marked a job as Business (`pipeline._domain`) | Business chats could be written into regular WhatsApp | Work folder is marked Business for good |
| 2 | Media folders hardcoded as `WhatsApp Images` etc. | No Business media copied | `adb.media_dirs(business)` |
| 3 | `convert` always started from the first iPhone backup | A second attempt dropped newer iPhone messages | Each backup's own database is kept in `ios_source/` |
| 4 | With no sample rows, names were written as plain text | The format that made WhatsApp report a damaged history | Left empty unless the build is seen using plain text |
| 5 | With empty tables, link columns were set to 0 | Links to rows that do not exist | Link columns stay NULL |
| 6 | Business voice notes not recognised by path | Shown as audio files | Path check extended |
| 7 | A chat identifier was written to the log | Privacy | Count only |

## Remaining risks

- The generic restore commands ask for a typed phrase and stay blocked for Business work folders.
- The work folder holds decrypted chats and an unencrypted iPhone backup. Delete it when finished.

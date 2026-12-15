# Migration guide: WhatsApp Business, Android to iPhone

Read `FEASIBILITY.md` first. Steps marked **changes a phone** need your decision.

Run commands from the repository folder after `source .venv/bin/activate`.

## 1. Make room

See `STORAGE.md`. The iPhone decides how much room it needs when `backup-iphone` starts; it asked for 63 GB on
2026-12-15, so have at least 72 GB free. An external drive formatted as APFS avoids the problem. Use one work folder throughout:

```bash
WORK=/Volumes/YourDrive/chathaul-business
```

## 2. Check what you have

```bash
chathaul doctor
chathaul business validate-backup --backup-dir ~/Desktop/WhatsAppBusinessBackup --against-phone
```

## 3. Back up the iPhone

Do this before touching the Android phone, because step 4 is expected to log the iPhone out.

1. In WhatsApp Business on the iPhone, also make an iCloud backup (Settings › Chats › Chat Backup).
2. If the Business app on the iPhone is nearly empty, send and receive a text and a photo first. The converter copies
   its conventions from real messages.
3. Run this with the iPhone unlocked, and enter its passcode when asked:

```bash
chathaul business backup-iphone --work "$WORK"
```

## 4. Get a crypt15 backup from the Android phone (changes a phone)

**Never uninstall WhatsApp Business or clear its data on the Android phone.**

1. Open WhatsApp Business and register the same number. Accept the restore if it is offered.
2. **Check that the old chats are there. If not, stop**: do not back up, as that could replace the good backup on the phone.
   Your copy on the Mac is safe.
3. Go to Settings › Chats › Chat backup › End-to-end encrypted backup. Turn it on and choose the **64-digit key**.
   Write it down.
4. Tap Back up and wait for it to finish.
5. Type the key when asked, or save it in a text file only you can read (`chmod 600 key.txt`) and add `--key-file key.txt`.
   If it is mistyped, ChatHaul says at which positions.

## 5. Decrypt

```bash
chathaul business prepare --work "$WORK" --from-phone
```

Add `--contacts contacts.vcf` if names are missing.

## 6. Register the iPhone again (changes a phone)

Register WhatsApp Business on the iPhone, check that its own chats are there, then take a fresh backup:

```bash
chathaul business backup-iphone --work "$WORK"
```

## 7. Convert and check

```bash
chathaul business dry-run --work "$WORK"
chathaul business convert --work "$WORK"
chathaul business validate-conversion --work "$WORK"
```

Stop if the result is not "complete and consistent".

## 8. Restore (changes a phone)

Read `ROLLBACK.md`. The iPhone needs about 12 GB free for the media (`KNOWN_LIMITATIONS.md`). Turn off Find My iPhone. Do not use the iPhone between step 6 and the end of this one: anything newer
than the backup is lost. The backup may be at most 6 hours old.

```bash
chathaul business migrate --work "$WORK"
```

## 9. Check the result

Open WhatsApp Business. Check a few old chats, a group, a photo, a voice note and a document. Then:

```bash
chathaul business verify --work "$WORK"
```

This needs room for another iPhone backup. Turn Find My iPhone back on.

## 10. Clean up

Once you are satisfied, delete the work folder and the key file. They contain your chats and an unencrypted copy of the iPhone.
Keep the original Android backup.

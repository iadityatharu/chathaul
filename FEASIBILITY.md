# Feasibility

**Verdict (2026-12-15): not possible today with the crypt14 backup alone. Plausible once WhatsApp Business on the
Samsung has produced a crypt15 backup, but nobody has confirmed the iPhone half for WhatsApp Business.**

## Blockers

### 1. The backup cannot be decrypted (hard blocker)

Every file header says the key was issued by WhatsApp. That key is in the app's private storage (`files/key`), which
needs root. A 64-digit key belongs to a different format. ChatHaul does not try to get around this.

The authorised way is to have WhatsApp Business open its own backup on the Samsung and make a new one:

1. Register the number on the Samsung again and let it restore.
2. Turn on End-to-end encrypted backup with a **64-digit key** (not a password or passkey).
3. Back up. This should write `msgstore.db.crypt15`, which ChatHaul can open.

What is and is not known about that:

- crypt15 decryption with the 64-digit key is proven for regular WhatsApp. The same format is expected for Business.
- Whether the Samsung still shows the old chats after logging in, or offers a restore, is **unknown**.
- Registering on the Samsung is expected to log the iPhone out. That the iPhone keeps its chats when it is registered
  again is **unconfirmed**, so it must be backed up first.
- The backups span three key generations. The current database and all extra files share the newest one, so the
  current `msgstore.db` is the right one to restore. Older snapshots may need older keys.

### 2. Not enough disk space

The iPhone asked for 123 GB and later 63 GB on 2026-12-15; the Mac has about 46 GB free. See `STORAGE.md`. The iPhone checks this against the size of the whole
backup, so keeping only some files does not help. Use an external APFS drive or free up space.

### 3. The iPhone's Business database has not been seen

Whether it matches regular WhatsApp can only be checked from a backup. `backup-iphone` reports it and `convert` stops
if something required is missing.

## Questions answered

| Question | Answer |
|---|---|
| Official transfer? | No. WhatsApp: "It's currently not possible to transfer chats from an Android device to an iPhone on the WhatsApp Business app." |
| Factory reset needed? | No. But a restore returns the **whole iPhone** to the moment of the backup |
| Is unrelated data replaced? | Yes, with its own copy from the backup. Anything newer, in any app, is lost |
| Are existing iPhone chats kept? | By design, and checked before any restore. Not yet proven on a device for Business |
| Will media open? | Unproven. It did not in the only real test; a likely fix is untested |
| Are the increments needed? | No. The full database is newer than all of them |

## Alternative: regular WhatsApp as a stepping stone

WhatsApp officially moves **regular** WhatsApp from Android to iPhone without a reset (Settings › Chats › Transfer chats).
In principle: switch the Samsung from Business to regular WhatsApp, transfer, then switch the iPhone to Business.

- It avoids the restore and handles media officially.
- The iPhone must not be registered on regular WhatsApp. It has regular WhatsApp installed, and WhatsApp says to
  uninstall it first. Any chats there would be lost unless backed up.
- iPhone chats cannot be merged with the transferred ones.
- That Business history survives the first switch is claimed only by third-party guides.

## Sources

- https://faq.whatsapp.com/686469079565350 (official transfer and the Business exclusion)
- https://github.com/ElDavoo/wa-crypt-tools (key locations, crypt14 and crypt15)

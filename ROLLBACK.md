# Rollback

**Status: tested with a fake iPhone only.** It uses the same restore as the migration, so if the iPhone refuses one it will
probably refuse the other. Keep the iCloud backup from the guide as a second way back.

## What you can go back to

| Copy | Where | Covers |
|---|---|---|
| Original Android backup | `~/Desktop/WhatsAppBusinessBackup` | Android chats and media; never modified |
| Untouched iPhone backup | `<work>/ios_backup_pristine/` | The whole iPhone at the **first** backup in this work folder |
| iCloud chat backup | iCloud | WhatsApp Business on the iPhone |

`migrate` checks that the untouched copy is complete and belongs to the connected iPhone before it asks for confirmation.

It is the first backup, not the latest. For a newer way back, start with a new work folder.

## Going back

Find My iPhone must be off, and the iPhone unlocked and plugged in.

```bash
chathaul business rollback --work "$WORK"
```

You type a phrase to confirm. Everything on the iPhone newer than that backup is lost, in every app.

## If something goes wrong

| Situation | Do this |
|---|---|
| Restore refused, `MBErrorDomain/211` | Turn off Find My iPhone and run `migrate` again |
| Cable pulled or Mac asleep during restore | Reconnect, let the iPhone start, then run `rollback` |
| WhatsApp says it has trouble reading the chat history | Do not tap recover. Run `rollback` |
| Chats fine, photos do not open | Known risk, no rollback needed |
| `rollback` itself fails | Finder can restore the untouched copy if it is copied to `~/Library/Application Support/MobileSync/Backup/` (untested) |

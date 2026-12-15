# Architecture of the Business workflow

The general design is in `DESIGN.md`. This covers what `chathaul business` adds.

| Module | Responsibility |
|---|---|
| `android/localbackup.py` | Finds and classifies encrypted files, checks MD5 trailers, lists media. Needs no key, never writes |
| `android/msgstore.py` | Parser (shared) plus `census`, raw counts used to measure completeness |
| `ios/validate.py` | Read-only checks: schema, backup completeness, existing chats, links, messages, media |
| `business.py` | The stages, safety checks and command line |
| `pipeline.py`, `ios/chatstorage.py`, `ios/backup.py`, `ios/device.py` | Shared with regular WhatsApp |

```
backup folder ─ inspect / validate-backup
      │ prepare (crypt15 + key)
      ▼
<work>/android/msgstore.db ──┐
iPhone ─ backup-iphone ──► <work>/ios_source/ChatStorage.sqlite
                             │ convert
                             ▼
              <work>/convert/ChatStorage.sqlite ─ validate-conversion
                             │ migrate (checks + typed phrase)
                             ▼
                  <work>/ios_backup ─ restore ─► iPhone ─ verify
<work>/ios_backup_pristine ─ rollback ─► iPhone
```

Decisions:

- **One work folder, one app.** It is marked Business when created and cannot be used for regular WhatsApp.
- **Validation is tied to the exact files.** `migrate` compares the SHA-256 of the database and of the media list.
- **One door to the iPhone.** `pipeline.ios_restore` and `ios_rollback` check the phrase, the backup, the untouched copy and the phone,
  whoever calls them.
- **The validator does not reuse the writer's lookups.** It compares the result with the parsed Android data and the untouched
  iPhone database.
- **Output is counts only.** No names, numbers, message text or label names.
- **The key is never a command-line argument.** It is typed hidden or read from a file.

## crypt14 file layout

Observed on 17 files from 2.26.48.77:

`varint length | protobuf header | ciphertext | 16-byte tag | 16-byte MD5 of everything before it`

Header field 2 (salts and IV) marks a WhatsApp-held key; field 3 marks the user's key.

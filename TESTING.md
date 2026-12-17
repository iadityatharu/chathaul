# Testing

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

140 tests on 2026-12-17, all offline with made-up data. `tests/test_security.py` has one or more per security finding.

| Requirement | Covered by |
|---|---|
| Format detection | `FormatTests`, `InventoryTests` |
| Database integrity | `test_checksum_detects_damage_and_truncation`, `test_validate_backup_flags_damage` |
| Schema conversion, counts, timestamps | `test_validation_catches_every_kind_of_damage` (nine kinds of damage) |
| Contacts and groups | `test_group_lid_mapping`, `test_import` |
| Media | `test_business_media_is_found_and_voice_notes_recognised` |
| Duplicates, missing records | `test_import_is_idempotent`, the damage test |
| Unsupported schemas | `test_unsupported_iphone_schema_stops_before_converting` |
| Failed migration, rollback | `test_failed_restore_can_be_retried_and_rolled_back`, `test_migrate_verify_and_rollback` |
| Safety | exact phrase, no keyboard, old backup, wrong iPhone, broken rollback copy, original unchanged |
| Regular WhatsApp untouched | `test_only_the_business_app_is_changed` |

## Run on the real setup

Read-only: `doctor`, `business inspect`, `business validate-backup --against-phone`. Also the refusals of `prepare` (crypt14),
`convert` and `migrate`.

`prepare` with the real crypt15 backup: decrypted, database intact, 2,049 chats and 42,105 of 48,875 messages readable.

## Not tested

- Anything with a real iPhone backup of WhatsApp Business.
- Any restore on this iPhone or iOS 27.2.1.
- The fake iPhone follows the regular WhatsApp schema, so passing tests say nothing about differences in Business.

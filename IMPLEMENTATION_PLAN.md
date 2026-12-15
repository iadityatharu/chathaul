# Implementation plan

| Phase | Content | State |
|---|---|---|
| 1 | Audit | Done: `AUDIT.md` |
| 2 | Feasibility | Done: `FEASIBILITY.md`, two blockers that need the owner |
| 3a | Core fixes found in the audit | Done, tested offline |
| 3b | Backup inventory and integrity | Done, run on the real backup |
| 3c | Prepare, convert, validate, dry run | Done, tested offline only |
| 3d | Migrate, verify, rollback | Done, tested with a fake iPhone only |
| 4 | crypt15 backup from the Samsung | Waiting for the owner |
| 5 | First iPhone backup: confirm domain and schema | Waiting for disk space |
| 6 | Convert and dry run with real data | After 4 and 5 |
| 7 | Restore, with approval | After 6 |

Decision points:

- **After 5:** if the Business schema differs, adapt the writer before going on.
- **After 6:** continue only if `validate-conversion` passes.
- **Before 7:** the owner accepts the whole-iPhone restore and the open media question.

Deliberately not built: crypt14 decryption (the key is out of reach without root), and replies, reactions and labels on iOS
(their format is not known well enough to write safely).

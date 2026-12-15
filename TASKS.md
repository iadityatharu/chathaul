# Tasks

## Needs the owner

- [ ] Measure the real iPhone backup size, then decide on the storage changes in `STORAGE.md`
- [ ] Approve the restore when everything else has passed

## Next, once possible

- [ ] First iPhone backup: confirm the Business domain, record its schema in `DESIGN.md`
- [ ] Dry run and validation with real data
- [ ] Compare a photo received on the iPhone with an injected one before the restore (`DESIGN.md` §7 item 1)

## Later

- [ ] Replies: find where the iPhone stores the quoted message's ID. `ZPARENTMESSAGE` is a guess; check `ZWAMEDIAITEM.ZMETADATA` too
- [ ] Reactions, edits, labels
- [ ] Names from `wa.db.crypt15`
- [ ] Business in the wizard

## Done

- [x] Business in the desktop app (2026-12-15): tested with synthetic data, no phone steps run through it yet
- [x] crypt15 backup with the 64-digit key, decrypted on 2026-12-15: 2,049 chats, 42,105 messages
- [x] Security audit and fixes
- [x] Audit, feasibility, core fixes, `chathaul business` commands, tests, documentation

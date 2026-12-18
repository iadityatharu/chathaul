# Known limitations

## Blocking today

- crypt14 backups cannot be opened.
- The size of an iPhone backup cannot be predicted; the iPhone gives it when the backup starts (`STORAGE.md`).

## Unproven

- The whole iPhone side for WhatsApp Business: domain, schema, restore. Another user reports success with an iPhone Air on iOS 27.2.1
  (upstream pull request #4); we have not checked that.
- Photos, videos, voice notes and documents opening after the restore. The fix from that report is in the code, untested here.
- Apps staying usable after the restore without being downloaded again.
- iOS 27.2.1 and iPhone18,3.

- Phone models other than Galaxy Z Fold4 and iPhone 13. Nothing is tied to a model, but nothing else has had a full transfer.
- Picking the iPhone when an iPad or a second iPhone is plugged in, and finding second copies of WhatsApp (dual apps, work
  profiles): tested with fake phones only.

## Message order in transfers made before 2026-12-16

ChatHaul numbered messages across all chats, while WhatsApp numbers them per chat. New messages then show up among the old
ones. Transfers made since are numbered per chat, and a conversion with the old numbering is refused. For an iPhone that
already has the problem: **Repair message order** on the Start screen, or `chathaul business backup-iphone`,
`repair-order` and `migrate`. It needs a new iPhone backup and one more restore, and keeps the messages received since. That restore contains only
this WhatsApp's data, so the rest of the iPhone is left as it is (its Photos library was not in that restore). If it fails, the
finished repair can be tried again without a new backup, after **Restart the iPhone**. The rollback copy is always the
first backup in the work folder, not the newest.
Done once on a real iPhone, 2026-12-18 (WhatsApp Business, iOS 27.2.1): all 41,217 messages kept, every chat in date
order afterwards, and the owner found WhatsApp Business correct. Plain WhatsApp: tested with made-up data only.

## What is carried over

| Data | State |
|---|---|
| Individual and group chats, text, times, direction | Yes |
| Group members, admins, senders | Yes |
| Starred messages, archived chats | Yes; a chat already on the iPhone keeps its own archive state |
| Locations, contact cards | Yes; only the first card of a multi-card message |
| Photos, videos, voice notes, documents, stickers, GIFs | Placed on the iPhone, opening is unproven |
| Media missing from the backup | Placeholder only |
| Contact names | From the Samsung's contacts or a `.vcf` |
| Replies | Text yes, the link to the quoted message no |
| Reactions, edit history, polls | No |
| Deleted messages, system notices, calls, status updates | No |
| Labels | Only through **Repair message order**, after the transfer; worked once on an iPhone (2026-12-18) |
| Quick replies, catalogue | No |

`convert` and `dry-run` print the real numbers. Labels you already have on the iPhone stay; one with the same name is reused. On one iPhone 19 labels with 475 chats were added, 24 labels in all, and WhatsApp showed them. Whether they reach linked devices is unknown.

## Media takes more room on the iPhone

WhatsApp keeps media per chat. In this backup 2.3 GB of files were sent to many chats, which makes 7,352 files and **about 12 GB on the
iPhone**. On the Mac the copies take no extra space (APFS).

## Other

- A restore affects the whole iPhone, not just WhatsApp.
- Increments are not read; a new backup on the phone folds them in.
- The wizard supports regular WhatsApp only. The desktop app supports both; its Business steps have only run with made-up data.
- The desktop app has no `verify` or `dry-run` for Business, and starts from the phone, not from a copied backup folder. Use the commands for those.
- Each time the desktop app quits or switches app, about 66 MB of unpacked engine stays behind as `_MEI…` in the Mac's temporary folder.

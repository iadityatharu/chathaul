# Storage needed on the Mac

> **Measured later on 2026-12-15: the iPhone asks for 123.0 GB, so B = 122.9 GB.** This replaces every estimate below. Peak with the
> optimisations is about 126 GB, plus a 3 GB reserve. The Mac has 45.9 GB free after a clean-up, so **it does not fit**; use an
> external APFS disk or first reduce what the iPhone holds.
>
> The estimates were wrong because they used `TotalDataAvailable` (200 GB), which appears to include space iOS can reclaim.
> `AmountDataAvailable` was 88.8 GB of 238.8 GB, so about 150 GB is occupied. Visible data explains only part of B: 35.7 GB app data
> and 20.6 GB media. The other ~67 GB is unidentified. `AmountDataAvailable` was 16.7 GB earlier, so B may change; measure again
> before acting on it.
>
> **Second measurement, same day: 63.1 GB** (B = about 63.0 GB), from `chathaul business backup-iphone`. The iPhone refused it with
> 47.5 GB offered, before sending files. With the optimisations the peak is about 66 GB, about 69 GB with the reserve.

Analysis of 2026-12-15. Optimisations marked "Done" are implemented. Sizes are decimal GB.

Free space: 20.4 GB (19 GiB). At least 3 GB should stay free: macOS had 9.8 GB of swap in use on the same disk.

## Size of one iPhone backup (B)

Earlier documents assumed B equals the iPhone's used storage (38.3 GB, 40 GB with margin). That was wrong: app binaries are
not backed up.

| Estimate | B | Basis |
|---|---|---|
| First guess, now doubtful | about 11 GB | The earlier iPhone had about 41 GB used and asked for 11.4 GB |
| Second guess | about 19 GB | 38.3 GB used minus 19.1 GB of app binaries |
| Evidence from this iPhone | probably about 20 GB or more | `idevicebackup2 backup --full` was refused with MBErrorDomain/105 while the Mac had 19 GiB (about 20.4 GB) free |
| Exact | not measured | `~/Desktop/chathaul-measure/measure_backup.py`; needs the passcode on the iPhone |

The refusal gives no exact figure, and assumes `idevicebackup2` reported the free space correctly (not checked). Plan with the
B = 19 column or worse until B is measured.

WhatsApp Business holds 117 MB in total on the iPhone. D is what changed between the first and second backup; 2 GB is assumed.

## Measured copy costs

On a separate APFS image, 400 MB backup and 200 MB media:

| Operation | Extra space |
|---|---|
| Untouched copy with `cp -Rc` (current code) | 0 |
| Second backup written in full (current code) | 100% of B |
| Second backup into a clone, 10% changed | 10% of B; the untouched copy stayed byte-identical |
| Inject media with `shutil.copyfile` (until 2026-12-15) | 100% of the media |
| Inject media with `cp -c` | 0 |

## Peak per stage

Total held in the work folder at the worst moment of each stage.

| Stage | Current code | Optimised | B = 11, current → optimised | B = 19, current → optimised |
|---|---|---|---|---|
| validate-backup | 0 | 0 | 0 | 0 |
| First iPhone backup, with untouched copy | B + 0.1 | B + 0.1 | 11.1 → 11.1 | 19.1 → 19.1 |
| prepare | + 2.5 (copies media again) | + 0.2 | 13.6 → 11.3 | 21.6 → 19.3 |
| Second iPhone backup | + B | + D | 24.6 → 13.3 | 40.6 → 21.3 |
| dry-run, convert, validate | + 0.5 | + 0.5 | 25.1 → 13.8 | 41.1 → 21.8 |
| migrate | + 2.4 (copies media again) | + 0.1 | 27.5 → 13.9 | 43.5 → 21.9 |
| verify with a fresh backup | + B | skip, or run after clean-up | 38.5 → 13.9 | 62.5 → 21.9 |
| rollback | 0 | 0 | no change | no change |

The check that wanted 40 GB is gone: the iPhone now decides, and ChatHaul shows the figure it gives.

## Verdict

With the optimisations and a 3 GB reserve, 20.4 GB is enough if B is at most about 15 GB. At B = 19, about 4.5 GB more must be
freed; at B = 20, about 5.5 GB. The refused backup points to the larger sizes, so **assume it does not fit today**. The current
code does not fit in any case. This is about storage only; `FEASIBILITY.md` lists the other blockers.

## Proposals

| Change | Saves | Risk |
|---|---|---|
| **Done:** use the iPhone's own answer instead of assuming 40 GB | Removes a misleading check | None: the iPhone refuses by itself if space is short |
| Second backup: clone the untouched copy, then back up incrementally into the clone | B - D | Finder works incrementally too, but ChatHaul has never done it. If the iPhone insists on a full backup, it needs B again |
| `prepare`: fetch only the new database, reuse the media already on the Mac | 2.3 | New media since 15 December must be checked for |
| **Done:** `inject`: clone media instead of copying | about 12 (one copy per chat) | None, with fallback to copying |
| `verify`: make the fresh backup optional | B | The result is checked by eye on the iPhone |

Rules: the incremental backup only ever starts from a clone of the untouched copy, never from a modified folder. The untouched copy is
never deleted, updated or used directly.

## Rejected

| Idea | Why |
|---|---|
| Streaming conversion | Saves less than 0.5 GB; the databases are small |
| Keep only WhatsApp files from the backup | The iPhone still demands space for everything, and the rollback copy would be incomplete |
| Restore only WhatsApp Business | Not known to be supported by iOS |
| Report more free space than there is | Risks a full disk during a backup |
| Skip the first backup or the untouched copy | Removes the way back |

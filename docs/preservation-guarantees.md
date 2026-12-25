# What MediaSorter guarantees about your files

This is the promise the default configuration makes, the exact limits of that promise,
and what to do when something goes wrong. It is written to be read before trusting the
tool with media you cannot replace.

## The default: Organize Only

Out of the box MediaSorter **only ever puts files in different places**. It copies,
moves, renames, and quarantines. It does not re-encode, repair, compress, or write
anything into your media.

Concretely, for every file:

- The destination holds **the same bytes**, verified by SHA-256 — not by file
  size, and not by trusting the operating system's copy.
- A copy is written to a hidden staging name first and only appears at its
  final path once it is fully verified. **A partial file is never visible.** A move
  within one volume writes no bytes: the same file gets its new name.
- The original's **modification and access times are applied** to the
  destination.
- **Nothing inside the file changes.** No EXIF write, no tag embedding, no
  container rewrite.
- In Move mode, the original is deleted **only after** the destination is
  verified and that fact is written to durable storage.

Derived information — AI tags, rule tags, corrected dates — goes to the operation
report. Tags also go to a `<file>.xmp` sidecar if you ask for one. It never goes inside the
media.

### Companion files move as one media unit

By default, recognized edit sidecars, Live Photo motion files, RAW siblings, video
thumbnails, and audio notes are bound to one primary in the same directory. The primary
alone decides the date, route, rename, collision suffix, and duplicate outcome. It
commits first; each companion then uses the same destination stem and the same
verified-transfer contract.

A unit takes one name as a whole. If either the main file's or a companion's name is
taken, the complete unit gets the same `_001` suffix, so two equally named sidecars both
arrive.

When a later run finds the main file already in the library, it compares each companion
by content. One that lies beside a copy of its photo counts as there. Any other companion
stays in the source and is reported, for example edits made after the first run, or a file
a power cut left behind. It is never added later, because an identical photo can have other
edits. Copy it there yourself if it belongs there.

Repeating a copy run adds nothing to the review folders either. A file whose identical
content is already at its place in `_undated`, `_junk`, `_corrupted` or `_copies`, plain
or with a collision suffix, is reported as already in the library.

If a companion cannot be verified, already committed members remain valid, the failing
source is retained in Move mode, and the report names an `incomplete_unit`. A crash
between members uses the existing manifest/journal reconciliation; it does not rely on a
new cleanup mechanism.

### Reading duplicate decisions

An associated file belongs to a photo/video: an XMP file can store metadata and
editing instructions; a Live Photo pairs a still image with a short video. Review
names the actual detected types and filenames instead of labeling every internal
media unit as a “file with companions.” Included associated files follow the main
file's destination; excluded files are explicitly left at their source. They are
not competing duplicate copies.

In an organizing run, the copy you select as the keeper goes to its own planned
sorting destination. The other copies go under **root-level `_copies/`**, mirroring
the keeper's folders. For example, `Y/M/D/photo.jpg` has extra copies under
`_copies/Y/M/D/`; associated files follow their own main photo/video there.
An undated or junk keeper has copies under `_copies/_undated/…` or `_copies/_junk/…`.
All special branches (`_copies`, `_undated`, `_junk`, `_corrupted`) begin at the
destination root, so date folders never hide them.
A file whose duplicate check preview could not finish (for example a video whose
frames were not compared) has no reviewed destination. The run leaves it, with its
companions, exactly where it is and reports it as kept in place; a later preview can
sort it.
The destination explanation recognizes those root branches explicitly; underscores
in parent folders or user folder names do not imply a quarantine outcome.
Browse's expanded cards, Details and Compare show the reviewed destinations from
the same plan as execution, including any collision suffix. Accepting a suggestion
directly from Browse is the same keeper decision as selecting it in the duplicate tab.
The folder preview also updates automatically: confirmed extra copies appear in
their actual root-level `_copies/` branch, and a set's cards list only the members
landing in that folder. Compare and the duplicate tab still show the complete set.
Pending destination calculations remain labeled pending. No transfer occurs in
the preview; changing the keeper, undoing a decision, or choosing “Not duplicates”
rebuilds it from the reviewed plan.

“Remove selected decisions” clears only explicit choices in selected editable sets;
other decisions, protected references and every file stay unchanged. The selection
remains available for another choice. “Clear set selection” only clears the selection.
Both review views share these controls, and decision changes persist with the plan.

Existing files are not reorganized automatically. Already saved frozen plans retain
their reviewed paths, including the older adjacent `_copies/` layout. Build a new
preview to use the root-level layout; a fresh decision is shown before execution.

In the desktop app a suggestion alone authorizes nothing. Every outstanding duplicate set must be
resolved before execution. “Not duplicates” keeps each member at its own planned
destination. A protected reference remains at its source path. **No file action
planned** means there is no transfer for that file; deduplicate-only mode also
leaves unique files at their source. A decision about files that need no transfer, for
example on a second run, changes nothing for them. Two decisions that contradict each
other about one file are refused before anything runs. Unsupported decisions are refused rather than
silently turning a no-action file into a sorting operation.

Extra copies are preserved, so moving them into `_copies/` on the same disk does
not free their bytes. Copy mode also retains input originals; Move mode removes an
input only after the destination is verified and durably recorded. `_copies/`
describes the output placement, independently of that source-retention choice.

## The limits, stated plainly

**Timestamps are best-effort by filesystem.** Not every filesystem can store a
nanosecond-precision time, and none can portably restore creation time, ownership, ACLs,
or extended attributes. MediaSorter applies what the target supports and **reports what
it could not reproduce** as a warning on that file. It never claims full preservation it
did not achieve. Byte identity is independent of this and always holds.

**Atomic no-replace publication is required.** On filesystems that support it, the
final path appears atomically and cannot clobber an existing file. Where that is
unavailable (some network shares, some removable media), MediaSorter fails closed
with `atomic_commit_unavailable`, retaining the source rather than risking a
check-then-replace race.

**Windows hides very long paths.** Unless long paths are switched on in Windows, no
program can open a folder whose path has more than about 260 characters. MediaSorter
lists such a folder under the places it could not read and marks the result as partial;
its files stay where they are.

**Quarantine is not a backup.** Files MediaSorter cannot place go to a named
folder under the destination. They are never deleted — but they live on the same disk as
everything else, so keep independent backups.

| Folder | Sent there when |
|---|---|
| `_undated/` | no usable date could be established, including implausible future dates |
| `_junk/` | thumbnail or cache debris |
| `_corrupted/` | the file could not be read or placed |
| `_copies/<keeper's relative folders>/` | content is another copy of the selected file; its folder context is mirrored beneath this root branch |

Content already verified in the destination is reported but not written again. Duplicate
copies are staged and verified like every other placement, never deleted without a verified
result, and carry their own date, source root, would-be path, and keeper relation in the
run audit.

**Companion recognition is intentionally bounded.** A same-stem arbitrary file
such as `README.txt` is not moved with `README.jpg`, and a recognized sidecar in a
different directory is reported as unmatched. `leave_in_place` deliberately splits
units; `ignore` restores media-only behavior. Conversion preserves companion bytes but
cannot rewrite references stored inside them, so Preview shows that limitation before
execution.

**What a scan does not look at is named.** An entry that cannot be inspected, such as a
path over the Windows length limit or a dangling link, is recorded as an issue and makes
the scan partial. Hidden folders (names starting with a dot) and the Windows folders
`$RECYCLE.BIN` and `System Volume Information` at the root of a drive are not entered.
Preview counts and lists them, and the run result repeats them; they are deliberate, so
they do not make a scan partial. Folders matching your own exclusions are only counted.

**A link never opens another folder of your library.** A symlink or Windows junction inside
an input is followed, unless it leads into, or contains, a reference, the destination,
another input or an excluded folder. That also holds for folders you skip for one run: a
skipped reference is left out of the comparison but stays read-only. Preview lists such
links with the skipped folders.

## Turning mutation on

Conversion, repair, embedded metadata, and tag embedding each require a reviewed
**mutation profile** — see
[`settings-reference.md`](settings-reference.md#media-mutation-profiles).
Switching on the setting alone is refused with `MUTATION_NOT_AUTHORIZED` before anything
is written.

The **Archive and normalise** preset and the conversion settings are ordinary conversion
to JPEG and MP4: the result is checked for being readable and complete, and the original is
kept. It is a lossy re-encode without a promise about visual quality.

Repair and embedded metadata replace a file with a checked new version. If another program
saved into the file meanwhile, both versions are kept. On Windows a program that has the file
open for writing is noticed until the old version is gone, on drives that support it (NTFS).
macOS, Linux and exFAT offer no such lock: what a program writes into the already open file
during the last comparison is lost. Do not edit photos in a library that is being processed.

A comparison ("already in destination", "looks like") describes the files as they were when
they were read. Its result is dropped when size, file ID or times show that a file changed
since then. Two versions with the same size and times cannot be told apart that way, so do not
edit photos while a run compares them. The comparison itself never removes an original: a file
reported as already there stays in the source.

Optimization, which would replace files under a quality promise, additionally requires a
per-format **validation contract** that has passed curated fixtures. No format has passed
yet, so optimization cannot run at all today — see [`optimization-contracts.md`](optimization-contracts.md) for what each contract will
have to prove, including that "visually lossless" is reported as *met configured
checks*, never as *identical*.

### Upgrading from a configuration that had these on

Conversion and embedded metadata edits stay as they were, and the profile is marked for
review. The next run stops with `migration_review_required` until you confirm them.

Two settings of files older than `mediasort-config-v3` are switched off instead: repair, and embedding
tags while tagging itself was off. They were on by default then, so the file cannot say
whether anybody wanted them. Switch them on again if you did.

### Rolling back

`reset_to_organize_only()` returns a configuration to the strict default. It can only
remove authorization, never grant it, so it cannot weaken the byte-identical guarantee
regardless of what it is applied to. Quarantined originals, journals, and reports are
never touched by a rollback.

This configuration rollback is **not an undo for a run**. MediaSorter has no run-level
undo, rollback, or automatic restore operation. Its safety mechanism is legibility
before commit: Preview records the winning and rejected date sources, matched rules,
category confidence, duplicate evidence, media-unit membership, and destination-path
derivation while the plan is built. Execute then presents re-runnable effects separately
from effects that remove, relocate, or rewrite originals, and requires deliberate
confirmation. If the plan or configuration changes, that confirmation is invalidated and
the impact must be reviewed again.

## When something goes wrong

Every failure carries a stable reason, the phase it happened in, and — most importantly
— **the source-safety state**: whether your original is still there. The full table is
in
[`integrity-baseline.md`](integrity-baseline.md#transfer-diagnostics). The one to
know is `redundant_verified_copies`: the destination is verified *and* the original
still exists. Nothing was lost; there are simply two copies.

### After a crash or power loss

On the next start, MediaSorter reads what it had authorized (the manifest) and how far
it got (the journal), then hashes what is actually on disk. It finishes records it can
prove, and it refuses to clean up anything it cannot. In particular it will not delete
an original unless the destination hashes correctly
*and* the commit was completely recorded before the crash, and never inside a folder that is
now a reference.

If the original is verified intact and nothing was published, there is nothing to decide and
the interrupted run resolves itself. Anything ambiguous is left exactly as it is and
reported for you to decide about, via `GET /api/diagnostics` →
`operations_needing_review`, after every restart until you acknowledge it or the files
settle it. The check runs in the background; changes to files wait for it, and if it cannot
run at all they wait until you repeat it or choose to continue without it. Full behavior:
[`state-and-recovery.md`](state-and-recovery.md#interrupted-media-operations).

## Where the evidence lives

| What | Where |
|---|---|
| Authorization for each action | `manifests/` in the data directory |
| Stage-by-stage execution record | `journals/` in the data directory |
| Per-run integrity report (hashes, bytes, outcomes, warnings) | `reports/<operation-id>.integrity.json` |
| Application logs | See `GET /api/diagnostics` → `logging.log_directory` |

Reports name your files; they stay on this computer. Diagnostic events, the log file and
exported support archives have paths and filenames tokenized and credentials removed. The
live list of a running sort shows real names, to the connected window only —
[`observability.md`](observability.md#privacy).

## Verifying the claims yourself

These are executable, not aspirational:

| Claim | Test |
|---|---|
| Byte identity across copy, move, rename, quarantine, duplicate | `backend/tests/test_organize_only_preservation.py` |
| Corruption and interruption never reach the destination | `backend/tests/test_integrity_baseline.py` |
| A verified copy survives interruption at every boundary | `backend/tests/test_fault_injection.py` |
| Restart classification and safe cleanup | `backend/tests/test_reconciliation.py` |
| Recovery removes nothing without durable evidence or inside a reference | `backend/tests/test_recovery_evidence.py` |
| Copy/move on either volume layout, full disk, locked files, mixed batches, migration, rollback | `backend/tests/test_transfer_end_to_end.py` |
| No credential, path, or media byte reaches an event | `backend/tests/test_events.py` |
| No optimizer runs before its contract is validated | `backend/tests/test_optimization_contracts.py` |
| Companion binding, unchanged eligible counts, unit placement, duplicate isolation, and incremental refresh | `backend/tests/test_companion_media_units.py` |

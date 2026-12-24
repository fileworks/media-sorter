# State paths, migration, and recovery

MediaSorter resolves desktop state through `PlatformDirs("MediaSorter", appauthor=False,
roaming=False)`. Configuration, non-roaming data, and logs are separate path *roles*
even on platforms where the operating system maps two roles to the same physical
directory.

The non-roaming data directory also contains `thumbnail-cache/`. This directory is
derived, budget-bounded state—not user data. It may be deleted while the application is
stopped; visible thumbnails are regenerated lazily. No cleanup timer runs in the
background. Cache corruption or an unavailable cache volume degrades to on-demand
rendering and does not affect source media, the catalog, operation history, manifests,
or journals.

## Current desktop paths

| Platform | Configuration | History database | Launcher and backend logs |
|---|---|---|---|
| macOS | `~/Library/Application Support/MediaSorter/config.json` | `~/Library/Application Support/MediaSorter/mediasort.db` | `~/Library/Logs/MediaSorter/mediasort.log` and `backend.log` |
| Windows | `%LOCALAPPDATA%\MediaSorter\config.json` | `%LOCALAPPDATA%\MediaSorter\mediasort.db` | `%LOCALAPPDATA%\MediaSorter\Logs\mediasort.log` and `backend.log` |
| Linux | `${XDG_CONFIG_HOME:-~/.config}/MediaSorter/config.json` | `${XDG_DATA_HOME:-~/.local/share}/MediaSorter/mediasort.db` | `${XDG_STATE_HOME:-~/.local/state}/MediaSorter/log/mediasort.log` and `backend.log` |

The migration manifest is `state-migration-v1.json` in the current data directory. It
records source fingerprints and outcomes so repeated or interrupted startups do not
create duplicate copies.

## Historical sources

Before normal config loading, database initialization, or file logging, a desktop
startup checks these historical locations:

| Platform | Historical config and database | Historical split-log directory |
|---|---|---|
| macOS | `~/Library/Application Support/mediasort/` | `~/Library/Logs/MediaSorter/` |
| Windows | `%LOCALAPPDATA%\mediasort\mediasort\` | `%LOCALAPPDATA%\MediaSorter\logs\` |
| Linux | `${XDG_CONFIG_HOME:-~/.config}/mediasort/` | `${XDG_DATA_HOME:-~/.local/share}/mediasort/logs/` |

Migration never deletes a legacy source:

- An absent destination receives an atomically installed, verified copy.
- Identical content or a same-file alias is recorded without replacement.
- Conflicting legacy content is retained in a collision-proof
  `legacy-<kind>-<UTC timestamp>-<fingerprint>...` file beside the current
  destination; the current destination remains authoritative.
- SQLite is copied through its backup API, including committed WAL state.
- A cross-process lock and atomic manifest make concurrent and interrupted
  startup retry-safe.
- An unrecoverable copy, verification, lock, or manifest error stops startup
  with the affected path instead of silently creating fresh state.

Explicitly overridden roots are operator-owned and are not treated as legacy migration
destinations or sources.

## Configuration and database recovery

`config.json` carries the current `mediasort-config-v3` schema marker. Saves use a
same-directory temporary file, flush and `fsync`, then atomic replacement. The previous
valid primary is kept as `config.json.bak`.

If the primary is malformed, MediaSorter preserves it as `corrupt-config-<UTC
timestamp>-<hash>.json` and restores a valid backup. If the backup is malformed too, it
is also preserved (with a collision-proof name), defaults are loaded, and both affected
paths are logged. A config declaring a future schema version is left unchanged and
startup fails actionably.

SQLite history uses `PRAGMA user_version`. Before an existing schema is upgraded,
MediaSorter writes and verifies `mediasort.db.pre-migration-v<from>-to-v<to>-<UTC
timestamp>.bak`. Each version step is transactional; unexpected schema or SQL failures
roll back and stop startup while the verified backup remains available.

## Interrupted media operations

Media mutations leave two durable records in the data directory:

| Path | Contents |
|---|---|
| `manifests/<manifest-id>.manifest.json` | The immutable authorization: source identity, expected hash and size, destination, effects, profile and rule versions |
| `journals/<manifest-id>.journal.jsonl` | The append-only, fsynced stage timeline; a terminal `state` record closes it |

The manifest is written before its journal opens, and no journal record returns to the
caller before it is flushed and `fsync`ed. A crash therefore leaves an ordered prefix,
never a rewritten record. A record counts only with its terminating newline: a last line
without one is ignored even if its text is complete, for journals and streamed
authorizations alike. A damaged record before the last one is an error, not the end of the
file.

At startup MediaSorter looks for journals that have no terminal record. That lookup reads
only the end of each file, so the application is ready at once; classification then runs in
the background. Until it has finished, every request that would change media (live sort,
library-audit, reconciliation and burst execution, permanent quarantine cleanup) is refused
with 409 `recovery_in_progress`. Reading, previewing and dry runs stay available. Shutting
down stops the check between reads and leaves the open journals for the next start.

If the journals cannot be listed, or the check breaks off, what an earlier run left behind is
unknown. Media changes then stay refused with `recovery_check_failed`, and the app offers two
ways on: check again, or continue without the check. Neither deletes anything, and continuing
holds only until the next start, which checks again. Each authorized action is compared against what is actually on disk by
hash, never by size or by assumption:

| Classification | Situation | What startup does |
|---|---|---|
| `completed` | Destination hashes to the authorized content and no source removal is outstanding | Closes the record; discards stages now proven redundant |
| `redundant_verified_copies` | Destination is verified and the original still exists | Removes the source **only** if the journal recorded the commit, no run or earlier recovery already concluded the action, and both files can be protected through deletion (currently Windows); otherwise leaves both copies and asks for review |
| `stage_recoverable` | No destination, but a staged file hashes to the authorized content | Keeps the stage; asks for review unless the original is verified intact and nothing was published |
| `resumable` | Nothing was published and the source still matches the manifest | Resolves itself: the original is intact, so a later run can sort it |
| `ambiguous` | Unexpected destination content, or no verified copy anywhere | Changes nothing and reports the operation for review |

Before every removal, recovery reads the commit from the reopened journal, hashes the copy
that stays once more, and asks for the reference folders configured at that moment. A file
inside a reference, also through a link or junction, is kept and reported; so is every file
when the references cannot be determined.

Cleanup only ever removes a stage whose own content was hashed again and is already
published at a verified destination. A leftover stage with other or unreadable bytes is
kept and reported, and a published file that disappears or changes before recovery
concludes stays unresolved. During a run a file counts as published once its destination is
durable and recorded, whether or not its stage could be removed. Removal is retried briefly
and again at the end of the run; a stage that is still locked is reported as
`leftover_stage:<name>` in the action's warnings and the integrity report, and is safe to
delete by hand. An action-level `terminal` record says that a run or an
earlier recovery finished with the action, never that its commit was proven. "Nothing
was published" needs a destination that is absent and was never recorded as committed;
after a commit attempt its folder must also be reachable, because a disconnected volume
looks the same. An error during recovery leaves the journal open for the next start. A crash-truncated final journal line is dropped before recovery appends to
it, so the timeline stays parseable.

### Decisions that stay open

What recovery cannot settle is stored in `recovery/<manifest-id>.recovery.json` before the
journal closes, so no crash or restart can lose the question. A decision has one of three
states:

| Status | Meaning |
|---|---|
| `unresolved` | Listed in `recovery_operations`; measured again, without changing any file, at every start |
| `acknowledged` | A person has seen it. Nothing was changed or proven; it stays listed but no longer holds up new work and is not measured again |
| `resolved` | The evidence settled it: everything is verified in place, or the original is verified intact and nothing was published |

An operation that recovery fails to examine is listed with its reason instead of stopping
startup or hiding the others, and is tried again at the next start. The same holds for a
journal that can be read but not written: nothing is cleaned up, and the files in question are
listed. If a decision or its acknowledgement cannot be stored, it is kept in memory until the
app closes and asked again afterwards. Decisions that an older
version already closed without storing them are not reopened: files may have been moved
deliberately since. The endpoints are in the
[API contract](kb-api-contract.md#interrupted-runs).

### Interrupted rewrites

Writing a date or keywords into a file, and repairing it, happens in a hidden folder
`.mediasort-rewrite-…` beside the file. The finished version takes its place by two renames.
After a power loss exactly between them the folder holds both versions: `previous.<ext>` is
the file as it was and the other one is the finished version. Move either back by hand and
delete the folder. Without a crash the folder disappears by itself.

## Saved plans

Every finished preview is saved as `plans/<plan-id>.plan.json` in the data directory, and
the answers given in Review beside it as `<plan-id>.review.json`. That is how Review
survives a restart. A plan can be run for 24 hours. Each new preview removes plans that
expired more than seven days ago and all but the ten newest.

## Overrides

| Variable | Effect |
|---|---|
| `MEDIASORT_CONFIG_DIR` | Configuration root. For backward-compatible Docker/headless deployments, it also supplies the data/database root when neither of the newer data/database overrides is set. |
| `MEDIASORT_DATA_DIR` | Non-roaming data root and default parent of `mediasort.db`. |
| `MEDIASORT_DB_PATH` | Exact SQLite file path; takes precedence over the data-root default. |
| `MEDIASORT_LOG_DIR` | Shared Rust launcher and Python backend log root. The launcher passes the resolved value to its backend child. |

The Docker volume continues to set `MEDIASORT_CONFIG_DIR=/config`, so existing
containers keep `/config/config.json` and `/config/mediasort.db`.

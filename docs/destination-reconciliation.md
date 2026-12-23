# Destination reconciliation

**Backend only.** The Review rework removed the surface that drove this, and no
CLI command replaced it, so `/api/destination-reconciliation` is currently reachable
only by calling it directly. The behaviour below is what those routes still do; nothing
in the shipped interface invokes them.

Reconciliation compares all configured inputs directionally against the organized
destination. It does not merge two libraries and never treats destination-only content
as unwanted.

Each media unit receives one classification:

- **matched** — byte identity is confirmed for the main file and every companion, and
  the unit is where a run would leave it (see below);
- **misplaced** — identity exists, but the unit is incomplete or its current path
  differs from today’s date/rename/category configuration;
- **missing** — no destination counterpart was found;
- **extra** — destination content has no counterpart in the connected inputs;
- **unknown** — coverage is unavailable or insufficient to make a claim.

A run leaves a file at the path implied by the current configuration, at the same name
with a collision suffix while the plain name is taken, in `_undated` or `_junk` when it
belongs there, or in `_copies`. A `_copies` file is accepted only when its name says it
came from this input and the folder it mirrors still holds the file it was set aside
behind. Being in a special folder is not enough on its own. With duplicate removal on, an
input whose complete content is already matched for another input is matched too, because
a run would skip it.

Every input first claims its own rightful place; only then are leftovers assigned. A
companion that is missing or has different content is never "matched". A different
companion is reported but not actionable, because the plan never overwrites it. If the
expected name belongs to another file, the plan places the whole unit under the next free
suffix.

Identity is **confirmed** only by matching SHA-256 content. A re-encoded image may be
**probable** only when a bounded perceptual distance and capture date/camera metadata
both agree. Probable evidence always shows both paths, distance, and metadata agreement,
and requires per-finding confirmation. It is never promoted to confirmed.

Coverage is shown beside the result. A disconnected input makes its units unknown, not
missing. When only some inputs are connected, the others are still compared and coverage is
partial. Extra findings have no checkbox and cannot be converted to deletion or
relocation by the backend.

Selected safe findings become the ordinary immutable copy manifest. The planner rechecks
source and destination fingerprints and rejects drift. It also rejects a report whose
settings, input folders or destination no longer match the configured library, and any
action that would write into a protected reference. Execution remains the same
standard impact-summary, action-journal, and verified-transfer workflow; reconciliation
does not introduce another mutation mechanism.

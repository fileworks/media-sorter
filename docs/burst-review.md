# Photo-burst review

Burst detection is optional and off by default. It is separate from exact and similar
duplicate detection because burst frames are legitimate alternatives, not redundant
copies.

A group is created only when all three signals agree:

1. consecutive capture times are within the configured window (three seconds by
   default);
2. a burst-specific perceptual-hash distance passes (four bits by default,
   tighter and independent from similar-media matching);
3. camera make/model identity is the same.

Exact duplicates are removed from consideration first. A media unit is one frame, so its
RAW sibling, motion component, or sidecar follows the primary as a whole. If burst
detection is disabled, none of this metadata, perceptual, or sharpness work runs.

## Default calibration

The defaults are pinned to the privacy-safe
`backend/tests/fixtures/burst-calibration.json` corpus. It retains only capture timing,
normalized camera identity, perceptual-signature vectors, scenario, and ground
truth—never user photographs. The corpus covers Apple, Google, Samsung, Canon, Nikon,
and Sony families; true bursts and moving-subject continuous shooting; and the three
high-risk negatives: two devices photographing one scene, distinct photographs in one
setting, and repeated shots over a longer period.

With the three-second, four-bit, same-camera defaults, all 18 true pairs of the 24 images
are grouped and none of the 258 other pairs is grouped: 0 recorded false positives and 0 recorded
false negatives. The largest adjacent true distance is 2 bits; the smallest visual
negative distance is 9 bits. These are regression rates for the checked-in calibration
corpus, not a claim that perceptual hashes can classify every camera or scene. Burst
review therefore remains disabled by default and always requires a person to confirm the
result.

Only candidate groups receive a reduced-resolution variance-of-Laplacian sharpness
score. It is part of the API response and names the proposed representative there; the
interface does not show it. Sharpness measures edge contrast—not aesthetics, faces, smiles,
composition, or intent. An unreadable score ranks after measured frames.

Every group requires review, and a burst is resolved exactly the way a duplicate set is:
it appears in Review's Resolve queue, one group at a time, with every frame side by side.
**Activating a frame keeps it** — by pointer or by its
number key. "These are not duplicates" keeps every frame and places each on its own, which
is the right answer for a continuous-shooting sequence somebody wants whole.

The keep rule chosen in Review suggests a frame for a burst as for any look-alike set. Smart
goes by picture size and not by sharpness; the other rules go by age, file size or folder.
The suggestion decides nothing until somebody accepts it, one set at a time or
for several at once. Non-selected whole units are proposed for the ordinary quarantine path
and are never deleted.

The app starts no run while a group is undecided; the button names how many are left. The
command line has no Review and knows no bursts: every frame gets its normal place, unless it
also counts as a similar photo. Then the [saved plan](headless.md) shows what happens to it.

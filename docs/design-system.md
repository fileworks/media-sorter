# MediaSorter design system

This is the implementation contract for the React interface. The final Open Design
artifact `mediasorter-final.html` in project
`eb5798f0-0ef4-4a7b-a645-5d5225dd9d80` is the visual reference; this document explains
where that contract lives in production code.

## Sources of truth

| Concern | Canonical implementation |
|---|---|
| Semantic color values and global control primitives | `frontend/src/index.css` |
| Tailwind names for colors, type, radii, shell geometry, workspace, and elevation | `frontend/tailwind.config.js` |
| Shared controls | `frontend/src/components/ui/` |
| Fixed shell and four-step navigation | `frontend/src/components/shell/` and `StageShell.tsx` |
| Product and repository identity | `branding/app-icon.svg`, `frontend/public/icon.svg`, and `.github/icon.svg` |
| Generated platform artwork | `scripts/generate_branding.py` |

Components must use semantic Tailwind names. Raw color literals belong only in the
dependency-free startup/crash surfaces or generated artwork. A new semantic role starts
as a CSS variable in both themes, is exposed in Tailwind, and is then consumed by a
component; do not introduce a one-off color at the use site.

## Semantic color language

| Role | Tokens | Meaning |
|---|---|---|
| Canvas and surfaces | `background`, `card`, `popover`, `surface-muted`, `muted` | page, cards, floating and quiet regions |
| Text | `foreground`, `muted-foreground`, `faint` | primary, explanatory, and metadata text |
| Action | `primary`, `primary-hover`, `brand`, `tint-primary` | primary actions, selection, changed values, pending work |
| Suggestion | `suggest`, `tint-suggest` | what a rule proposes and nobody has taken yet |
| Success | `success`, `decor-success`, `tint-success` | verified, confirmed, complete |
| Warning | `warning`, `decor-warning`, `tint-warning` | caution and meaningful differences |
| Error | `error`, `destructive`, `tint-error` | failure or destructive action only |
| Information | `info`, `tint-info` | neutral information and read-only references |
| Structure | `border`, `input`, `ring` | boundaries, form edges, and keyboard focus |

`brand`, `decor-success`, and `decor-warning` are decorative. Text uses the matching
contrast-tested semantic token. Focus is always a visible two-pixel `ring` treatment.

**One hue, one meaning.** `suggest`, a violet, is advice the reader has not
taken: the recommendation panel, the "Recommended" badge, the dashed edge on a
proposed copy, the "suggested" tag in Browse, and the button that accepts a
proposal. `success`, the green, is a settled fact: a decided set, a kept copy, a
completed run, a passing safety check. They once shared a colour, so a plan full of
untaken offers looked like a plan full of confirmations. `destructive` is the filled
pairing of `error` and never forks from it.

A disabled control changes its fill, its edge and its ink. `opacity` is never
used to convey state on anything carrying text — it drags contrast-tuned copy
below the floor at the moment somebody is trying to read it. A region that is
readable but not editable carries `.read-only-region`, which drains colour, and is
bounded by a native `fieldset[disabled]` — never `inert`. Both stop every control
inside and remove it from the tab order; only `inert` also makes the text
unselectable, and a read-only screen is one you were sent there to *read*, so its
paths, values and planned destinations have to stay selectable and copyable. The
fieldset disables every native `input`, `select`, `textarea` and `button` beneath it
with no prop threaded through each field, and each picks up its own `:disabled`
styling — which is the part a reader actually recognises as "not enabled". A locked
settings group also carries a padlock chip in its sticky heading, because the one
banner at the top of the screen scrolls away.

## Geometry and typography

- Geist Sans is the UI family outside Windows; Windows uses its native Segoe UI
  through `--font-ui` for readable compact text in WebView2. Geist Mono is reserved
  for paths, filenames, values, ordinals, and shortcuts. Geist fonts are bundled
  locally. UI text uses normal font features and browser text rendering.
- The body is 13px. A screen heading is one compact 18px line with its
  explanation beside it, because height is scarce on laptops; Review also puts “Calculate
  again” on that line. Section headings are 14–16px; metadata never drops below
  10px outside Windows and 11px on Windows, with at least a 16px line box there.
- Spacing follows a 4px base: 4 / 8 / 12 / 16 / 20 / 24px, with 8 / 12 / 16 dominant.
  Padding, margins and gaps use whole steps. The 2px sub-step is reserved for the
  optical inset inside a chip and for a baseline nudge between two lines of text;
  it is never spacing between components. Half-steps — 6, 10 and 14px — are not
  part of the scale.
- The app tile is inset within its 1024px canvas at Apple's documented
  **824/1024** macOS grid, and the mark is centred within the tile at
  `scale(1.45)` — about 76% of its width. Which of those two numbers you can
  actually see depends on the platform: macOS 26 normalises every legacy `.icns`
  onto the 824/1024 plate, rescaling the artwork's opaque bounds to reach it
  whatever they were authored at, so on macOS the tile ratio changes nothing and
  only the mark's share of the plate reads as large or small. (Verified with
  `NSWorkspace.icon(forFile:)` on 26.6: this app, Mail, Notes, Terminal and VS
  Code all render their plate at exactly 412px of 512.) Linux retains that canvas.
  Windows does not normalize the plate: the generator crops the canonical tile
  and centres it at **94%** of the ICO canvas, with every 16–256px frame derived
  from that Windows source. At native `Ready`, the shell also sets `ICON_BIG` from
  the executable's shared 256px ICO resource: Tauri's normal window-icon path
  only sets the small title-bar icon, which otherwise becomes the taskbar fallback.
  Windows owns that shared handle for the process lifetime and scales it for DPI.
  The ICNS and other canonical assets keep their macOS
  padding. An earlier revision inset the
  tile to 744/1024 to look smaller in the dock, which that normalisation now
  undoes; all it bought was an upscale on macOS and an undersized icon
  everywhere else. All three numbers (tile ratio, tile centring, mark centring)
  are asserted against the rendered PNG by `scripts/generate_branding.py`,
  because a geometry that lives only inside an approved blob drifts and the icon
  has shipped at the wrong size more than once. `branding/app-icon.svg` is the
  drawing; `branding/app-icon.png` is rendered from it by `maintenance`'s
  `identity/icons.py` and is what `make branding` consumes — changing the drawing means
  re-rendering it and updating `APPROVED_SOURCE_SHA256`. `icons/icon.icns` is
  listed in `tauri.conf.json`'s bundle icons — without it Tauri synthesises its
  own icon set from the PNGs and the verified `.icns` never ships.
- Radii resolve to exactly three values and there is no fourth: 6px for anything you
  press (`rounded-control`), 10px for rows, nested surfaces and media frames
  (`rounded-panel`), 14px for top-level cards, sections and dialogs (`rounded-window`).
  **Write the semantic name, never the Tailwind alias.** `sm`/`md`/`lg`/`xl`/`2xl` still
  resolve to the same three values so third-party markup keeps working, but a component
  that spells ten pixels `rounded-md` in one file and `rounded-lg` in the next says
  nothing about whether the two were meant to match — all three spellings were in use.
  A bare `rounded` was the other leak: `DEFAULT` was unmapped, so it was Tailwind's own
  4px on 29 elements, most of them checkboxes. It now maps onto the control step, and
  `interactionContracts.test.ts` fails on either regression. Cards take a one-pixel
  border and no shadow; shadows are reserved for dialogs, toasts, and primary-action
  emphasis.
- A **marked item** in a list or rail — the current setting in the Configure rail, a
  selected set in the review queue — takes a 3px `primary` pill, vertically centred and
  shorter than the row (`absolute … h-4/5 w-[3px] rounded-full bg-primary`). Not an
  inset box-shadow: a shadow follows the row's own radius, so the rail tapered at both
  ends and read as a crescent beside the row rather than a marker on it. The left border
  in `DestinationTree` is a different thing and stays — contiguous across adjacent rows,
  it draws a spine down a subtree rather than marking one row.
- The workspace is capped at 1480px (`max-w-workspace`). The shell rails are 48px for
  the title bar, 62px on wide desktop / 56px on tablet for the stepper, and at least
  60px for the action bar.
  Content, stepper and footer share `.workspace-frame` and its side padding.
  The main scrollport reserves scrollbar space on both edges, keeping it centered.
  Sticky setting-group headers meet that scrollport at `top: 0` so clipped row
  text cannot show through a gap above the heading.
- Controls come in two heights and no others: **32px** for a toolbar (`Button` `sm`,
  `Select` `sm`, `Segmented` `compact`, the search field) and **36px** for a form
  (`Button` default, `Select` `md`, `Input`, `Segmented` default). There used to be
  four — 32, 36, 38 and 40 — so a select standing beside a button in the same row was
  6px taller than it for no reason anybody could name. Coarse pointers raise `.ui-button`
  to 44px.

## Workflow and component rules

The visible flow is Folders → Rules → Review → Run. Rules offers presets and
optional detailed settings without adding another required step. Every screen has one
persistent primary action at the bottom right and a quiet safety or estimate sentence in
the footer. Review has destination-browse and duplicate-decision modes and opens on the
duplicates while any are undecided. Colour carries one meaning each: red error, orange
warning, green success, violet recommendation. Every recommendation uses the shared
`Suggested` mark; a settled keeper is `success` and solid. Either mode can decide a set,
in bulk as well as one at a time, so a run can be finished without opening the
decision queue at all.

Browse decisions update both the plan and folder preview as soon as the backend
resolves the reviewed placements. Outstanding sets stay together; confirmed sets
show only the copies that belong in each actual folder, including root-level
`_copies/` with the keeper's relative hierarchy beneath it. Each file appears once, with the local and whole-set counts
distinguished. A pending path is labeled as pending rather than guessed. Compare
and decision controls still resolve the complete set from any projected folder.
If decisions empty the selected branch, Browse returns to the whole result after
the destination calculation completes.
Suggested and Kept are independent labels. Compare
stays open after Apply, with Next available and saving/retry feedback in place.
Presets are one radio list. Choosing one applies it at once and offers Undo; one that
rewrites or removes originals asks first. Settings stay readable while a plan locks them.

`SelectedSetActions` owns the identical selection scope and actions in Browse and
duplicate review. “Remove selected decisions” and “Clear set selection” are separate:
the former resets only editable explicit choices and confirms the exact scope;
the latter never changes decisions. Decision resets use neutral confirmation styling
because no file is deleted; focus returns to the selection's Decide action when
resetting disables its trigger. Accepting a rule's recommendation uses `suggest`
styling, including the selected-set dialog. German duplicate terminology is “Gruppe”; label
the main photo/video and actual associated file types rather than internal units.
Preflight uses `StateView` to show the actual localized blocker and its severity;
calculating impact is a loading state, not a recovery error or a preservation claim.

Use the shared `Button`, `Select`, `Input`, `Toggle`, `Modal`, `Tooltip`, `SettingRow`,
and `StateView` before adding local control chrome. A component owns its layout; global
CSS owns tokens, native control normalization, motion accessibility, and the two review
row grids below.

### Search, filters and charts

`SearchField` and `FilterSelect` are the only search and filter controls. A filter
that narrows is tinted, and one “Reset filters” clears search and filters together.
What a filter hides is not acted on: in Review's duplicate list, selecting all,
accepting suggestions and resetting decisions cover the sets shown, and stepping
walks those. In Browse the same holds for a selection; its bar about open sets names
the whole plan and acts on it.

`components/ui/charts.tsx` draws every chart. Each mark has its number in text, so
nothing depends on colour or length alone. `lib/runParts.ts` splits a run into the
same parts, in the same order and colours, for the report and the history. In a
report the numbers are counted from the file records and open exactly those records;
tiles, charts and the table answer to the same filters. A bar is coloured by what became of
its files, never by a colour of its own.

A long table carries one search field above it and its filters in the column headers,
next to the sort arrow (`Menu` with `groups`). Its columns have fixed shares of the
width, so sorting and paging move nothing, and it starts with ten rows a page.

A suggestion is violet with a star everywhere: `Suggested` for a label, the `suggest`
button variant for taking one. Nothing else uses either.

The run screen's log shows one line per file in the report's own words. `lib/runLog.ts`
decides which backend lines a person sees; event codes and hashed paths are not among
them.

### Review row grids

Browse is a table in everything but markup, so its column template lives once in
`index.css` as `.asset-grid` rather than inline on each row. The header row shares the
class with its rows, which is what stops a heading from naming a column the rows do not
have.

| Class | Columns | Drops at 1280px | Drops again at 900px |
|---|---|---|---|
| `.asset-grid` | select · thumbnail · name · date · status · destination | destination | status moves below the name |

Columns drop from the right, least-decisive first — a destination is recoverable from
the row's detail view, a file's name is not. Dates show the calendar date without
time-of-day. Status stays readable; destination cells offer pointer/keyboard
tooltips and open the detail view for the full path.

Resolve had a second grid of the same shape, with columns for size, date, date source and
destination. It is gone. Members of an exact set are byte-identical, so four of those
columns printed the same value once per row while the two facts that *can* differ — the
source folder and the recorded date — were given no more weight than the four that
cannot. A duplicate set is a list of copies, not a table of facts: a copy row leads with
the folder, follows with date · size · destination in one quiet line, and puts keep on
the copy it acts on. Compare concerns the whole set and sits above its copies.

Collapsed Browse set headers offer **Compare** beside **Decide this set** in both
list and grid views; **Accept recommendation** uses the shared `suggest` variant.
Associated-file badges name detected types (for example, “with XMP”), with actual
filenames and placement behavior in the explanation. Standalone photos with an
internal unit ID do not receive that badge. Companion status badges use 11px medium text, ordinary glyph
shaping and nonshrinking boxes; never squeeze their text to fit a narrow column.
Collapsed set filenames keep their own space: local/whole-set counts wrap beneath
them when needed instead of shrinking the filename to zero on narrow screens.

Rows quote destinations relative to the library root and folders by their leaf name
(`relativeDestination`, `folderLeaf` in `lib/reviewRows.ts`). Absolute paths repeat one
machine-specific prefix down the whole column and truncate away the part that differs;
the full value stays on the element's `title`.

Browse windows both its list and its grid. The grid's folder headings scroll with their
tiles, and the line holding focus stays rendered with its neighbours so Tab continues there.
A virtualized list keeps its column header inside the scroll container as a sticky row.
A header outside one is offset by the scrollbar and drifts out of line with its columns.

## Motion

- Color and opacity transitions: about 150ms.
- Screen entry: 3px upward fade over 160ms.
- Toggle and media fades: 200ms.
- Progress changes: 300–500ms.
- Buttons have a restrained pressed state; movement must never encode status by itself.
- `prefers-reduced-motion: reduce` removes animations, transitions, and smooth scrolling.

## Responsive contract

- Minimum supported width: 320px.
- Below 768px only the active workflow step is shown; the footer gives Back and the
  primary action equal space.
- From 768px, Review fills the window (`.workspace-fill`, `.fill-screen`, `.fill-pane` in
  `index.css`): the page itself does not scroll, each pane scrolls its own content and
  ends at the footer. Below that, panes stack, stay bounded and the page scrolls.
- Two-column recipe, plan, configure, review, compare, and approval layouts collapse to
  one column before their content becomes cramped.
- Long paths truncate with an accessible title. Long option labels wrap; comparison
  tables scroll inside their own bounded region. No inner pane may widen the app shell.
- Acceptance checks cover 1440px desktop, 960px tablet, 390px phone, and the 320px
  minimum. They check the document and every scroll container for unintended horizontal
  overflow.

## Identity contract

Every Fileworks repository shows the same blue tile with one white object on it.
All six drawings, and every tracked copy of them, come from one module,
`maintenance/identity/icons.py`; the preview cards and their public copy from
`maintenance/identity/social_previews.py`. Each repository keeps its copy at
`.github/icon.svg`, shows it in the README at 72×72 above the title, and stores a
1280×640 `.github/social-preview.svg` plus PNG. Regenerate from the workspace parent:

```bash
python -m maintenance.identity.icons
python -m maintenance.identity.social_previews
```

GitHub's social-preview setting still requires uploading the resulting PNG.

MediaSorter uses the same tile as `frontend/public/icon.svg`, `favicon.ico` and, drawn
with the `brand` tokens, as `AppMark`: the logo keeps its colours in both themes. Desktop
bundle artwork uses `branding/app-icon.svg`; the generator applies the platform
geometry described above. Never hand-edit generated PNG, ICO, ICNS, BMP, or DMG artwork;
change the canonical SVG/generator and run:

```bash
backend/.venv/bin/python scripts/generate_branding.py
backend/.venv/bin/python scripts/generate_branding.py --check
```

# In-Game Stage Editor Memory-Card Foundation

## Scope

The in-game editor stores semantic component overrides, not a Dolphin
savestate and not a copied GRCS package. The base stage remains the source of
visuals and collision. A saved record says which stable component identity was
changed and which authored properties override the base definition.

The dedicated GameCube memory-card filename is `MeleeStageBuilder`. It is
separate from Melee's normal save data.

## Semantic Records

Each fixed-size component record identifies:

- the stage receiving the edit
- the exact base package version, identity version, and SHA-1 from the ISO
- the edited component
- an optional source stage/component for a duplicate or imported component
- position, rotation, and non-uniform scale
- hidden and deleted state
- drop-through, left ledge, right ledge, and techable flags
- material, traction, and layer overrides
- owning base identity and whether the component is itself a base
- an optional movement-route override in the sparse motion table introduced in v10
- an optional component shape override in the v11 sparse shape table

Surface bits record explicit edits. An absent bit preserves each native collision
line's material, drop-through behavior, and ledge permissions, including mixed
surfaces within one base. Selecting `Native` material removes the material bit;
boolean toggles remain explicit even when their value matches the base's
aggregate display value. Undo, duplication, mirroring, and card reload retain
this distinction. No additional card fields or format version are required.

An exclusive stage-bounds record stores left, right, top, and bottom blast
coordinates with a zero component identity. Component scale uses signed X for
mirroring and positive Y. Both record types retain the same 80-byte layout;
ownership uses the word reserved in v2. V4 adds exclusive initial-spawn and
respawn records: mask `0x8000` or `0x10000`, component identity zero, player
index 0–3 in `duplicate_ordinal`, and finite stage coordinates in x/y. All
other edit fields are zero; the stage's exact base identity remains required.
The bounds, initial-spawn, respawn, and component key spaces are separate.

Valid v2, v3, and v4 banks remain readable with no favorites. V5 retains its
favorites, and v6 also retains its stage catalog. V2–v5 load with an empty
stage catalog; v2–v6 load with no per-stage music preferences. V7 retains its
music. V2–v7 load with no random-stage exclusions, matching the earlier cold-boot
behavior. V8 retains its random exclusions. V2–v8 have no custom names;
v9 retains its names. V2–v9 have no motion overrides and inherit the package's
motion. V10 retains those motion overrides. V2–v10 have no shape overrides
and inherit the package's authored shape. The reader accepts v2–v11; every
new save writes v11 while preserving existing records, motion and shape
overrides, favorites, catalog, music, random exclusions, and names.
V2 records
cannot claim v3 ownership/bounds fields, and v3 records
cannot claim v4 spawn fields. V5 keeps the same stage record layout and adds
global catalog preferences described below.

The format is deliberately bounded:

- 384 records total
- 128 records per stage
- 32 stages with geometry records
- 80 bytes per on-disk record, plus 44 bytes for each explicit motion override
- 128 global favorite component kinds, stored separately from stage records
- 32 catalog entries shared by independent copies and deleted packaged stages
- 96 stage IDs in the saved selection order
- 96 stages with music preferences, each with at most 16 selected tracks
- 96 logical stage IDs excluded from random selection
- 96 custom names, each at most 31 ASCII characters
- at most one sparse motion entry per component record, up to 384 entries
- at most one variable-size shape entry per component record, up to 384 entries;
  each nonempty field has at most 64 controls and 122 triangles

These are independent limits. Their combined encoded size must also fit the
bank; a save that exceeds that size is rejected without truncating data.

Component and package identities are stable 32-bit hashes supplied by the GRCS
runtime contract. Original stage records use `GrCustomMetaMetadata.stage_id_hash`;
catalog copies use their independent logical stage ID. In both cases,
component records use `GrCustomMetaComponent.id_hash` and
`GrCustomMetaComponent.prototype_hash`. Every record for a stage must also
carry the same GRCS package version, identity version, and compiler-produced
package SHA-1. The runtime applies a derivative only when all four base
identity fields match: stage hash, package version, identity version, and
package SHA-1. The format rejects mixed base identities, zero target
identities, duplicate target component identities, half-specified prototypes,
unknown property bits, non-finite transforms, zero X scale, and non-positive
Y scale. The exclusive bounds record instead validates ordered finite bounds.

Format v1 did not identify its base package. It is therefore never guessed,
silently loaded, or automatically migrated. If either bank is recognizably
v1 and no valid v2–v11 bank exists, the transport reports
`GR_CUSTOM_EDIT_CARD_LEGACY_FORMAT`. Back up the card first, then use the
editor's two-confirmation erase flow to delete only `MeleeStageBuilder` and
initialize a new v11 file. Melee's normal save remains untouched.

## Global Favorites

Favorites use the stable `GrCustomMetaComponent.prototype_hash`, so the same
component kind stays favorited across stages and instances. They are not
stage overrides and do not carry a stage/package identity. Keys from other
packages remain stored even when the current catalog does not contain them.
The complete global set is limited to 128 nonzero, unique 32-bit hashes;
overcapacity is rejected before a write instead of truncating the set.

V5 and later use the existing 64-byte bank header. Offset 36 holds a big-endian u16
favorite count; v5 reserves bytes 38–63 as zero. Immediately after the
`record_count * 80` stage-record bytes, the payload contains `favorite_count`
big-endian u32 keys in strictly increasing order. Both sections participate
in the payload CRC. The header's record/stage counts exclude favorites.
With all 384 records and 128 favorites, header plus payload occupies 31,296
bytes, within the existing 32 KiB bank. File size and stage capacity do not
change.

Preference saves replace only the global key set and preserve every stage
record. Stage saves and stage resets preserve the favorites. The combined
stage-and-favorites save commits both in one bank generation, so START does
not leave preferences behind. Only an explicit erase of the whole dedicated
editor file removes both. The desktop decoder reports `favorite_count` and
eight-digit hexadecimal `favorite_keys`; its stage-delete operation also
preserves them.

The editor keeps a baseline of the favorite set loaded from the card. A clean
reload refreshes the live catalog. After a failed save, a reload starts with
the fresh card set, applies local removals relative to that baseline, and adds
local additions. This preserves changes made elsewhere, including keys absent
from the current package. If the merged set exceeds 128 keys, the editor keeps
its working choices and baseline unchanged and reports the capacity error.
Successful preference and combined saves advance the baseline; they do not
clear unsaved geometry unless the stage itself was also saved.

## Persistent Stage Catalog

V6 and later append catalog entries after the favorite keys, then the ordered
stage IDs. The following big-endian header fields describe these sections;
v7 adds music, v8 adds random exclusions, v9 adds custom names, v10 adds
the sparse motion table, and v11 adds the sparse shape table:

| Offset | Size | Meaning |
| --- | --- | --- |
| 38 | 2 | Catalog entry count, at most 32 |
| 40 | 2 | Ordered stage ID count, at most 96 |
| 42 | 2 | Reserved, zero |
| 44 | 4 | Next logical copy ID; zero starts allocation at 1 |
| 48 | 2 | Music preference count in v7+, at most 96; zero in v6 |
| 50 | 2 | Random exclusion count in v8+, at most 96; zero in v6–v7 |
| 52 | 2 | Name count in v9+, at most 96; zero in v6–v8 |
| 54 | 2 | Motion entry count in v10+, at most the record count; zero in v6–v9 |
| 56 | 2 | Motion entry size: 44 in v10+, including when count is zero; zero in v6–v9 |
| 58 | 2 | Shape entry count in v11, at most the record count; zero in v6–v10 |
| 60 | 4 | Total shape-table bytes in v11; zero in v6–v10 |

Each 32-byte catalog entry contains a logical stage ID at offset 0, immutable
package stage ID at 4, package version at 8, identity version at 10, and the
20-byte package SHA-1 at 12. A copy has distinct nonzero logical and package
IDs and a valid exact package identity. A deletion marker has equal nonzero
IDs and all package identity bytes zero. It hides a packaged custom stage
without changing the ISO. The stage-select adapter protects retail stages
and neutral templates from deletion; the raw card transport does not infer
that policy from hashes.

Order IDs must be unique and nonzero. Copies must appear in the order; deleted
packaged stages must not. Reordering retains prior IDs absent from the caller's
current package at the end. Copy allocation skips all known order, record,
catalog, package, music-preference, random-exclusion, and name-only IDs, then advances the persistent
counter. An allocated ID returned when an asynchronous write starts remains
provisional until that write succeeds.

Duplication validates the exact source package binding and every saved source
record, copies those records under the new logical target ID, and inserts the
copy after its source. It also copies the source's saved music preference under
the new logical ID. Component IDs, clone prototype IDs, owner references,
and every edit value stay unchanged. A source without saved overrides produces
a catalog entry with no records. Deleting a copy removes only its catalog entry
and overrides; deleting a packaged custom stage adds a deletion marker and
removes that stage's overrides. Both delete operations also remove that stage's
music preference. Copies remain independent when their source is deleted.
The existing stage-reset operation removes overrides while retaining the
catalog entry and music preference. Favorites and every unrelated stage's
records and music survive all operations.

At maximum capacity, 384 records, 128 favorites, 32 catalog entries, 96 order
IDs, and the header occupy 32,704 bytes before adding any music preferences.
V7 keeps the existing 32 KiB bank and 64 KiB file and checks combined capacity
for every write. Capacity errors reject an operation instead of saving a
partial result. Catalog mutations use the same stale-card validation and
alternate-bank commit as stage saves; the loaded catalog changes only after a
successful write.

The desktop decoder exposes `catalog`, `catalog_order`, and `next_catalog_id`,
including copies with no override records. Rehydration resolves a copy through
its immutable `package_stage_id_hash` and names exports by logical copy ID so
two copies of one package cannot overwrite each other's authoring files.

## Per-Stage Music

V7 stores the music preference count as a big-endian u16 at header offset 48.
Music records follow the ordered catalog IDs and participate in the payload
CRC. Each 72-byte record contains:

| Offset | Size | Meaning |
| --- | --- | --- |
| 0 | 4 | Nonzero logical stage ID |
| 4 | 1 | Mode: 1 Random, 2 Playlist |
| 5 | 1 | Selected track count, at most 16 |
| 6 | 2 | Reserved, zero |
| 8 | 64 | Sixteen big-endian u32 stable track keys |

Default is represented by the absence of a record. Random has count zero and
all track words zero. Playlist has 1–16 distinct nonzero keys; unused words
are zero. Records are strictly ordered by stage ID, while playlist key order
is retained. Invalid modes, duplicate stage IDs or track keys, nonzero reserved
fields, and music for a catalog deletion marker are rejected.

Preferences apply to retail, imported, template, and copied stages. They do
not require a GRCS package identity and do not consume the 32 geometry-stage
limit. Copies use their independent logical ID. Unknown track keys remain on
the card so another build can use them; playback filters unavailable tracks
and falls back to the existing stage/global music settings when none remain.

A music save changes one stage's preference and preserves all geometry,
favorites, catalog entries, ordering, and other music. Choosing Default removes
only that preference. Geometry saves, geometry resets, favorite saves, and
reordering preserve music. Duplication inherits a separate preference, and
catalog deletion removes the deleted stage's preference. Music writes use the
same stale-card checks, alternate-bank commit, and failure rollback as other
saves.

For counts R (records), F (favorites), C (catalog entries), O (order IDs),
M (music preferences), D (random exclusions), N (names), P (motion entries),
and S (total shape-table bytes), header plus payload uses
`64 + 80*R + 4*F + 32*C + 4*O + 72*M + 4*D + 36*N + 44*P + S` bytes. This must fit the probed bank size
(normally 32,768 bytes), in addition to each count limit. All 96 full playlists
fit when other sections are empty; all sections cannot reach their individual
maxima simultaneously. Overcapacity is an error, never silent truncation.

The desktop decoder exposes `music_count` and `music`, with eight-digit
hexadecimal `stage_id_hash` and `track_keys` plus mode `random` or `playlist`.
Music-only stages remain in this separate preference list; they are not
reported as geometry that can be rehydrated into a GRCS authoring file.
The Python bank encoder accepts the same list through its optional `music`
argument. Its geometry-reset operation preserves every music preference.

## Random-Stage Eligibility

V8 appends up to 96 big-endian u32 logical stage IDs after the music records.
The big-endian u16 count is at header offset 50; v8 reserves bytes 52–63.
These IDs are excluded from random selection. Absence means enabled. The list
is strictly increasing, nonzero, and unique, and cannot contain a catalog
deletion marker. Unknown IDs remain stored for builds with different catalogs.
They also reserve their identities during copy allocation.

The pool is evaluated against the visible logical catalog, not immutable asset
slots. Hidden template assets and deleted entries never become random choices.
A saved copy inherits its source's eligibility independently. Deleting a stage
removes its exclusion; resetting geometry preserves it. Music, favorites,
geometry, and reordering operations preserve the complete exclusion list.
Random selection with no eligible stages remains on Stage Select and explains
that the pool is empty; it does not silently re-enable stages.

Random toggles update the catalog's in-memory draft immediately. Launching a
stage or leaving Stage Select or the legacy Random Stage menu flushes the
changed logical IDs together in one asynchronous bank transaction. Returning
all toggles to their saved values requires no write. The draft remains
authoritative for random selection and survives music saves, catalog moves,
reloads, and save errors. Duplicating a stage saves the copy with the source's
current draft eligibility, without flushing the source or other draft flags.
Deleting a stage removes that stage's draft; other changes remain pending.

`mnCustomStageCatalogFlushRandom()` starts this batch, and shutdown refuses an
unflushed draft. After a failed flush, cancel returns to the menu with the draft
intact; the next save reloads the card before applying remaining changes. This
also handles uncertain writes that already committed, without repeating them.
Only explicitly changed IDs are applied, preserving unknown exclusions and
unrelated card contents. Stage geometry still saves only through the editor's
explicit START action. The deferred transaction does not require a new payload section.

`mnCustomStageCatalogSetAllRandom(enabled)` changes only the currently visible
logical stages. `mnCustomStageCatalogToggleAllRandom()` turns all of them off
when any are enabled, or turns all on when none are enabled. Both use the same
lazy draft and preserve unavailable IDs on card. Returning to the saved values
remains a no-write operation.

V2–v7 banks contain no exclusions. Previously, the packaged random-stage menu
changed an in-memory array that was reset to all enabled on a cold boot; it did
not persist the pool to the retail save. V8 therefore defaults older banks to
all visible stages enabled and leaves the retail save's stage mask untouched.

The desktop decoder reports `random_disabled_count` and `random_disabled`,
using eight-digit hexadecimal logical stage IDs. Its encoder accepts the same
list through `random_disabled`. The new section shares the existing payload
CRC, combined bank-capacity limit, stale-card validation, and alternate-bank
commit. A failed write preserves both the previous pool and all other data.

## Custom Stage Names and Default Groups

V9 appends names after the random-exclusion IDs. Header offset 52 stores the
big-endian u16 count. Each 36-byte row holds a big-endian logical stage ID and
32 name bytes. Names are 1–31 ASCII letters, digits, spaces, or hyphens, with
no leading/trailing space, a NUL terminator, and a zero-filled tail. Rows are
strictly sorted by nonzero logical ID; duplicates and deleted-stage names are
invalid. Absence preserves the default package/copy label. Unknown stage IDs
remain stored and reserve their IDs during copy allocation.

The controller keyboard edits a local draft. START submits one asynchronous
`mnCustomStageCatalogRename(index, name)` transaction for an editable custom
stage/copy; an empty string removes its override. B leaves the stored name
unchanged. Retail and imported stages are not renameable in the catalog UI.
The card APIs are `grCustomEditCardBeginSaveStageName`,
`grCustomEditCardGetStageName`, and `grCustomEditCardCopyStageNames`.

A named stage's duplicate receives its name followed by ` Copy <logical ID>`,
truncating the parent portion as needed to retain the full unique ID. The name,
geometry, music, random eligibility, and catalog entry commit in one bank.
Deleting a catalog stage clears its name; geometry reset preserves it. All
unrelated saves retain names. Capacity failure preserves the previous bank,
and retry after an uncertain copy also checks the intended copied name.
The desktop report exposes `name_count` and `names` (logical ID plus `name`),
and its geometry-reset operation preserves this section.

Without a saved order, the logical catalog groups the six protected neutral
originals first, authored stages and saved copies next, then imported stages.
Each group's existing asset order is stable. A saved user order overrides
these defaults. A new neutral copy is placed after the custom group when the
current groups are contiguous; in a manually interleaved order it remains
adjacent to the source. Custom-stage duplication stays adjacent to its source.
Other entries retain their relative order, including unavailable saved IDs.

## Movement Overrides

V10 introduced the sparse motion table after the custom-name rows; v11 retains
it unchanged. The fixed component record remains 80 bytes. Property bit
`0x00020000` means that the component
record has exactly one motion entry. Absence preserves the package's movement;
an explicit stopped override suppresses it. Bounds and spawn records cannot
carry this bit. The motion table is covered by the same payload CRC as every
other section.

Each 44-byte entry uses big-endian integers and IEEE-754 binary32 coordinates:

| Offset | Size | Meaning |
| --- | --- | --- |
| 0 | 2 | Zero-based index into this bank's complete record array |
| 2 | 2 | Reserved, zero |
| 4 | 1 | Type: 0 stopped, 1 linear ping-pong, 2 closed loop |
| 5 | 1 | Point count: 0 stopped, 2 linear, 2–4 loop |
| 6 | 2 | Cycle duration in gameplay frames |
| 8 | 2 | Phase offset in gameplay frames |
| 10 | 2 | Reserved, zero |
| 12 | 32 | Four `(dx, dy)` pairs, eight bytes per point |

Moving routes require a duration of 2–65,535 frames and phase strictly below
duration. Every offset must be finite and within ±20,000 stage units. Unused
points are zero. Type 0 requires count, duration, phase, and every coordinate
to be zero; it is a stored choice, not a missing override. Coincident points
are valid. Linear motion travels between its two XY points and back in one
cycle; a loop visits all points, including the last-to-first segment, in one
cycle. Each loop segment receives an equal share of that time.

All points, including point 0, are offsets from the component's authored
origin. Moving the component translates its entire route. Scaling or rotating
its geometry and collision does not scale or rotate those offsets. The native
editor exposes routes only for the reviewed Randall and Smashville platform
definitions and checks that the saved route type matches the definition.

Entries must have strictly increasing, unique record indices. Every index
must exist and refer to a record with the motion bit; every record with that
bit must have an entry. Unknown types, reserved bytes, malformed dimensions,
or mismatched coverage reject the bank. V2–v9 records cannot claim the new
property bit.

Record indices are local to the encoded bank, not persistent identities.
Removing a record also removes its motion entry; encoding rebuilds the
remaining indices against the final record order. Deleting an authored piece
may retain a deletion record and its motion, while deleted clones are omitted
from the saved record set. Stage duplication copies
motion values with its records and receives new table indices. Native stores
keep motion with each semantic record, so sorting, deletion, and replacement
cannot detach a route from its component. The desktop deletion encoder also
remaps surviving motion entries instead of copying their old indices.

The Python report attaches `motion` to its owning record, with type `static`,
`linear`, or `path`, plus `period`, `phase`, and independent `dx`/`dy` point
offsets. Rehydration converts these to absolute authoring points using the
component origin; a stopped override becomes an explicit `motion: null`.
The larger encoded payload still must fit the existing bank. Failure preserves
the selected old bank; it never truncates routes or resets the card.

## Shape Overrides

V11 appends its shape table after the motion table. Property bit `0x00040000`
requires exactly one entry for that component record; bounds and spawn
records cannot carry it. Entries follow increasing record indices and contain
big-endian u16 record index, reserved zero, point count, and triangle count,
then 16 bytes per control and four bytes per triangle. Header offsets 58 and
60 give the entry count and exact total table length. The table is covered by
the payload CRC. Its contribution to S is `8 + 16*points + 4*triangles` for
each entry, including an eight-byte explicit reset with both counts zero.

An absent property preserves the package's authored field. An explicit reset
removes it and is exposed to authoring JSON as `shape: null`. Nonempty fields
retain the source/target control coordinates and explicit triangulation;
readers validate the complete field before accepting it. V2–v10 records cannot
claim the shape bit. Missing or extra entries, incorrect indices, nonzero
reserved bytes, invalid meshes, and a mismatched table extent reject the bank.
The [component shape contract](component-shapes.md) defines coordinates,
topology, validation, and the corresponding GRCS package extension.

Shape values belong to semantic records, not their encoded row numbers.
Stage duplication copies them independently; deletion removes the affected
entries, and encoding assigns surviving entries their new record indices.
An authored piece's deletion record can retain its field for later editing,
while deleted clones are omitted. Unrelated geometry and preferences remain
intact. The native and Python encoders enforce the combined bank-size limit
before writing: a large mesh set cannot truncate the card or discard another
stage's data.

## Native Semantic Store

The on-disk 80-byte record differs from both native structures.
`GrCustomEditOverride` is the public expanded record with an inline decoded
shape. `GrCustomEditStore.records` instead holds 124-byte
`GrCustomEditStoredOverride` entries: the 120-byte semantic prefix, including
motion, followed by u16 shape offset and size. Those fields address a
store-owned 64 KiB arena containing the encoded shape header, points, and
triangles, without the table's record-index prefix. An explicit reset occupies
four arena bytes; an absent shape uses zero offset and size.

Use `grCustomEditFormatAppendRecord` to validate and compact a full record,
and `grCustomEditFormatGetRecord` or `grCustomEditFormatCopyStage` to expand
records at the UI boundary. `grCustomEditFormatReplaceStage` takes expanded
records; never cast or pass the compact `store.records` array as that input.
Equal fields may share immutable encoded bytes within one store. Relative
offsets make whole-store copies independent, and record replacement repacks
retained fields instead of retaining pointers into another store. Semantic
equality compares field content, not arena offsets. The current store occupies
125,856 bytes; the three-store card workspace occupies 377,568 bytes.

## Crash Recovery

The file contains two independently valid banks. Each bank is four sectors,
where the sector size comes from `CARDProbeEx`; the code does not assume an
8 KiB sector. A bank contains:

- magic and format version
- monotonically increasing generation
- exact bank and payload sizes
- record and stage counts
- global favorite count (v5)
- catalog count, order count, and next copy ID (v6)
- music preference count (v7)
- random-stage exclusion count (v8)
- custom name count (v9)
- sparse motion count and 44-byte entry size (v10)
- sparse shape count and total table size (v11)
- payload CRC-32
- header CRC-32

A save reads both banks, accepts valid v2–v11 data, and selects the newest valid
generation. It then writes v11 with the next generation to the other bank. An
interrupted write cannot invalidate the previously selected bank. Generation
comparison handles unsigned wraparound.

On a standard card with the 8 KiB sector size reported by `CARDProbeEx`, each
four-sector bank is 32 KiB. Two banks therefore make the dedicated editor file
64 KiB total, or eight GameCube memory-card data blocks. The format does not
depend on a large Nintendont memory-card image. Nintendont supports emulated
memory cards, but the current runtime acceptance proof uses a persistent
Dolphin folder card and a fresh Dolphin process.

Before overwriting, the transport confirms that the card still contains the
generation and semantic store that were loaded. A swapped card, external edit,
missing file, or unexpected valid generation returns `STALE` instead of
silently replacing data.

## Runtime API

`grcustomeditcard.h` exposes:

- asynchronous load
- replace-and-save overrides for one stage
- save the complete favorite set with `grCustomEditCardBeginSaveFavorites`
- atomically save stage overrides and favorites with
  `grCustomEditCardBeginSaveStageAndFavorites`
- delete-and-save one stage's overrides
- erase the dedicated editor file
- explicit shutdown that releases scene-scoped card workspaces
- list saved stage identities
- copy one stage's records
- copy the full global favorite set with `grCustomEditCardCopyFavorites`
- copy catalog entries and ordering with `grCustomEditCardCopyCatalog` and
  `grCustomEditCardCopyCatalogOrder`
- duplicate a saved stage with `grCustomEditCardBeginDuplicateStage`
- remove a catalog copy or packaged custom stage with
  `grCustomEditCardBeginDeleteCatalogStage`
- reorder the catalog with `grCustomEditCardBeginReorderCatalog`
- save or clear one stage's music with `grCustomEditCardBeginSaveMusicPreferences`
- read one stage's music with `grCustomEditCardGetMusicPreferences`, or copy
  all preferences with `grCustomEditCardCopyMusicPreferences`
- read one stage's random eligibility with `grCustomEditCardRandomEnabled`
- save one stage's eligibility with `grCustomEditCardBeginSetRandomEnabled`, or
  copy the exclusion list with `grCustomEditCardCopyRandomDisabled`
- apply multiple changed ID/value pairs in one transaction with
  `grCustomEditCardBeginSetRandomBatch`
- duplicate with the source's unsaved random choice atomically using
  `grCustomEditCardBeginDuplicateWithRandom`
- save/read/copy custom names with `grCustomEditCardBeginSaveStageName`,
  `grCustomEditCardGetStageName`, and `grCustomEditCardCopyStageNames`
- duplicate at an explicit insertion index with `grCustomEditCardBeginDuplicateAt`
- generation, sector-size, format-error, and raw CARD-error diagnostics

Callers start an operation and call `grCustomEditCardPump()` from their scene's
frame integration point, including the VS editor and stage-selection menus.
Pumping starts at most one asynchronous CARD
operation or advances one completed state. Read, write, create, delete, and
mount use the asynchronous SDK APIs; no synchronous read/write is performed
from a per-frame callback. The UI disables conflicting actions while
`grCustomEditCardIsBusy()` is true. A 600-pump watchdog bounds every operation.
If a probe remains busy or an asynchronous callback never arrives, the
transport reports `GR_CUSTOM_EDIT_CARD_TIMEOUT`. A timed-out
`CARDReadAsync`/`CARDWriteAsync` first calls `CARDCancel()` and enters a
dedicated settle state. Close, unmount, and transient-buffer release remain
unreachable until the canceled callback/result has arrived, so the transport
cannot free an I/O buffer still owned by CARD.

The card control state is small and permanently resident. The three-store
semantic workspace is allocated when stage selection, an editor, or a normal
custom-stage launch requests a card load. Stage selection caches the chosen
music preference before releasing its card workspace. The CARD work area and
one-bank I/O buffer are
allocated after `CARDProbeEx` reports the sector size, then released as soon
as that operation unmounts. The semantic workspace and clone ownership remain
match-scoped after play resumes so `START` pause followed by `Y+B` can reopen
the editor against the exact live derivative. They are released on scene reset. No editor HUD or
large editor/card buffer is created on VS CSS.

Controller teardown is also pumped asynchronously. Resume/reset remains paused
in a shutdown state until CARD cancellation and unmount settle. A new editor
entry waits for that shutdown before initializing its load, which prevents a
rapid play/reset/re-entry sequence from misreporting the previous operation as
the new load's result.

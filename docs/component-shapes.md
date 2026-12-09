# Component shape contract

A component's optional `shape` is an instance-local piecewise affine field:

```json
{
  "version": 1,
  "points": [[0, 0, 0, 0], [1, 0, 1, 0], [1, 1, 1, 1], [0, 1, 0, 1]],
  "triangles": [[0, 1, 2], [0, 2, 3]]
}
```

Each point is `[source_x, source_y, target_x, target_y]`. Coordinates use the
immutable component-local collision bounds, normalized to 0–1 with Y up. The
four original controls are bottom-left, bottom-right, top-right, top-left.
Their source coordinates never change. A collapsed collision axis uses the
component's visual dimension, centered at local origin zero, matching
`grCustomMetaGetComponentLocalBounds`; it is not centered on the floor line.
Position, rotation, scale and motion remain separate operations after the field.

The mesh has at most 64 controls and 122 explicitly stored CCW triangles.
The browser and low-level cage helpers project insertion to the closest outside cage edge, measured
in world units after nonuniform scaling. Only edges belonging to one triangle
are eligible; internal triangulation edges are excluded. The projected fraction
is used on both source and target edges, splitting the incident triangle without
changing the field. A projection onto an existing control selects it instead
of adding a duplicate. Ties retain first-seen triangle/edge order. Existing
source controls retain their identities. Stretch changes only the selected
target or mirrored targets. Preserve may prepare additional support topology
at the start of a drag, then reuses it while moving targets.

Existing files may contain interior controls, which remain valid; Stretch makes
off-outline controls available for editing.
Low-level authoring helpers retain cell insertion for those fixtures and files;
the browser's Add Point action only creates outside-edge controls. The browser
control outline is the collision-bounds cage, including the visual-dimension
fallback for a flat platform. The controller editor exposes the original
collision perimeter as described below; artwork vertices are not handles.

Validation requires complete, non-overlapping source coverage, finite float32
coordinates, consistent shared edges, and no target folds or crossings. Every
source/target cell and exterior-strip Jacobian must have determinant greater
than 1e-6. Source doubled areas must sum to 2 within 1e-5. The browser refuses
invalid drags and retains the last valid shape. Native and Python readers must
reject invalid saved data before modifying geometry.

The logical deformation field outside the collision cage uses
`A(p) + F(clamp(p)) - A(clamp(p))`, where `F` is the interior field and `A` is
the affine map of original controls 0, 1 and 2. Exterior strips split at their
boundary controls; the four exterior quadrants use `A`. Source artwork bindings
compose this extended field with their logical anchors as described below. Preview triangles and
collision lines must split along these region boundaries before mapping. A
single affine matrix or moving only existing endpoints cannot reproduce the
shape. Texture attributes belong to original triangles and must interpolate
at every new subdivision vertex.

## Protected base surfaces

Bases with both floor and non-floor collision use **Top surface only** reshape.
The rule uses the reviewed library's base category (or an explicit package base
flag) and immutable source collision, not a component-name exception. Native
menus, loaded pieces and collision protection share the generated reviewed
registry; a saved ownership flag cannot disable reviewed terrain protection.
This also covers portable bases whose package records lack the base bit.
Floor-only platforms and other piece categories keep their existing reshape
behavior. Preserve and Stretch both obey base protection.

Editable handles and new points lie on the original floor, outside a five-world-
unit radius of every floor/non-floor junction. The ledge lip, its nearby top
surface, walls and underside remain at their original coordinates. This leaves
the middle of a long single floor editable while protecting its recovery edges.
Selection alone does not materialize a cage or dirty the stage.

Protection covers complete surfaces: preparation inserts fixed supports at
protected-line/cage intersections; candidate validation checks every affine
fragment. Pinning only the original collision vertices would allow the line
between them to bend. A top edit must also retain floor classification. An
invalid move keeps the last valid shape and explains the protected surface or
floor constraint. Surface-kind overrides cannot bypass this editing policy.

An unchanged base side keeps its source collision normal even if adjacent
deformation cells shear; whole-piece rotation/reflection still transforms that
normal. This prevents an unmoved diagonal wall from becoming a floor and
extending Melee's connected floor chain beyond the flagged ledge. Actual moved
surfaces in older unrestricted shapes retain the existing runtime behavior.
Old saved geometry is not silently rewritten: a base whose protected surfaces
were already changed must use Reset Shape before further reshaping. For these
protected bases, Reset Shape restores the original shape and automatic surface
types together in one undoable action; other surface properties remain intact.
Existing conflicting surface-type overrides also require this reset.

## Preservation and intentional stretching

**Preserve** is the default for new edits. Both modes keep every unselected
visible control and original outline vertex fixed. Preserve can relax hidden
interpolation supports and couples the selected underside section on thin platforms.
**Stretch** fixes all other unmarked cage controls, including exposed interior
controls. If a direct move would fold the field, explicitly marked hidden
helpers may adapt while those fixed controls retain their positions.
This is an editing preference: switching it changes neither the
current shape nor history, and loading an existing save leaves its logical
controls and collision unchanged. Existing deformed artwork uses the current
source binding described below; its appearance can therefore improve or change
without rewriting the save.
The current shape is the rest shape, including earlier stretching. Reset a
previously stretched piece before editing if its original thickness is wanted.

On the first accepted movement, both modes materialize all original outline
vertices without changing the existing field. Preserve also prepares needed
support sections. The drag then solves from that stable rest shape rather than
accumulating changes each frame. General components use a bounded
as-rigid-as-possible (ARAP) solve in physically scaled local coordinates, with
hard anchors on visible controls and source-outline points. The native editor
latches these anchors for the drag; hidden off-outline box caps can follow an
upward floor instead of blocking it at the original bounding rectangle. The
browser exposes unmarked cage-boundary controls and retains those visible anchors.
Only hidden supports may relax. Before either mode starts a drag,
bounded edge flips improve source triangles in physical coordinates. Preserve
also conditions the materialized outline before inserting support sections, so
long arbitrary diagonals do not consume the point budget with needless section
intersections. A flip is
allowed only where the adjacent old triangles have the same affine mapping,
so it cannot smooth away an existing bend. This avoids long scaffold diagonals
blocking ordinary peaks while retaining every control coordinate. Preparation
is cached for the gesture. The grabbed controls reach their requested targets,
subject to the normal fold and capacity guards.

An otherwise refused thick-outline move may prepare one perpendicular hidden
support section and retry with the same authored/original pins. This lets a
sloped side point move beyond the original rectangular scaffold without moving
the other visible handles. Successful ordinary moves keep their existing
topology; added supports remain subject to the same capacity and fold checks.
This is still a bounded solver, not a guarantee that every simple target
outline is reachable: its proposed interior triangles can fold even when the
visible perimeter has no crossings. Such a refusal keeps the last valid edit.

The native general solver keeps five local/global ARAP rounds. Each global
step directly solves the constrained system using prepared, diagonally scaled
LDLᵀ factors. One owned cache retains the immutable rest graph and factors,
keyed by the complete rest cage, physical metrics, selected and mirrored
controls, axis and fixed-control mask. Requested drag targets, live local
rotations and right-hand sides are recomputed rather than cached. Mirrored
edits reduce the system to constrained displacement variables, preserving prior
asymmetry while enforcing opposite horizontal and equal vertical displacement.
Hard controls are restored exactly in normalized coordinates. Failed
factorization, nonfinite results or unresolved folds leave the previous shape
intact; prepared rest topology and output are published only after full validation.

Thin platforms use a generic classifier, without asset-name exceptions: the
original collision outline must be a connected, monotone, nonvertical floor-only
chain, and physical height must be at most 20% of width. Matching displacement
along the selected source columns lets the underside follow the floor while
preserving those columns' separation. Other columns and existing peaks remain
fixed; preparation subdivides their support sections to prevent bridging
triangles from folding. This is not exact perpendicular thickness at steep
bends or sharp corners. Enclosed bases use the general solver even if scaled thin.

The result remains a baked control mesh. Preservation runs only while
editing; gameplay and rendering do not run the solver. New generated supports
carry saved helper roles, described in the format sections below. They count toward the existing
64-control and 122-triangle limits, and an edit that cannot fit is refused
without losing the previous valid shape.

Creating a new logical point prepares the current policy's hidden scaffold in
that insertion's existing undo transaction. The sampled deformation field and
all existing control targets stay unchanged; if preparation cannot fit, the
ordinary valid insertion is retained. While Reshape is open, drawing may warm
one cold source mesh per draw for the selected identity field without submitting
extra geometry. For an existing imported handle, selection can also query the
future rest scaffold privately, using the same selected-point, mirrored-point
and outline preparation order as the first move. This does not dirty the stage
or publish geometry, a history entry, collision slot or GPU packet.

The UI owns one source snapshot and prepared candidate, keyed by the exact cage
and helper roles, selected owner and point pair, deformation policy, transforms,
bounds and immutable outline descriptor. Outline replacement, selection, policy,
source or transform changes invalidate reuse; leaving Reshape or starting a drag
clears the preview. Active dragging skips this key comparison and preparation.
The renderer copies the candidate into its frame context while retaining the
real component or clone owner separately for source validation. The added fixed
storage totals 6,420 bytes: 1,468 for metadata, 2,048 for frame contexts, eight for
renderer globals and 2,896 in the UI workspace.

Preview-created cache entries initially retain exact source-byte validation.
After a real draw matches the complete cache key and all referenced source
bytes, an uncertified entry may acquire the live owner's archive certificate.
The existing ownership, source-tree membership and descriptor/display/attribute
range checks must all pass; preview warming alone cannot confer that certificate.
Later certified hits still validate the live archive generation, ownership,
descriptors and pose. A failed proof keeps ordinary byte validation, with no
additional storage or change to the cache budgets, geometry or GPU lifetime.

Warming is best effort. An immediate select-and-drag can begin before all source
meshes are ready, and target-dependent topology repair can require a different
cache entry. The authoritative movement and cold rendering paths remain valid;
selection, policy and topology transitions are not guaranteed to be stall-free.

### Source artwork bindings

Logical point constraints and 3D artwork attachment are separate. The generated
`grcustomartworkprofiles.inc` maps an original artwork position `p` to a logical
anchor `q`. Rendering evaluates `p + F(q) - q` in XY and retains the original Z.
The residual between artwork and anchor preserves local bevel/detail offsets.
The component's default chart is shared across its material groups and linked
roots. A reviewed source mesh family can supply a more specific chart where
actual connected detail rails establish a correspondence. New editing points
need no new per-vertex metadata. Piece translation, rotation and scale still
apply outside this deformation.

`stage-editor/components/artwork-profiles.json` records source archive hashes,
ownership measurements, definition/collision fingerprints and explicit policies.
Regenerate with `uv run python tools/generate_artwork_profiles.py`; use
`--check --verify-assets` to verify the generated header and local source files.
The current 41 identities cover all 39 editable offered pieces and the additional
Dream Land/Yoshi native bases: 24 floor-only platform rail mappings, 13 local
horizontal-floor detail bands, and four identity policies. Thin rails normalize
actual visual depth to logical cage depth. Floor bands preserve nearby bevel
offsets and fade continuously into the rest of the body. All original collision
segments remain pinned, including chart crossings between their endpoints.

Battlefield's two lower body wings additionally have a reviewed mesh-family
chart. Its connected outer/inset rail stations share logical anchors across
depth, while every original collision segment stays pinned. The family is
resolved from the canonical source component, including palette copies and
instances; clones retain independent shape owners. Archive offsets document
provenance and are never runtime pointers. Descriptor/display/position signatures
and the normalized source pose must match. Reflected drawing accepts only the
canonical shallow mesh copy with the known cull-direction swap. The renderer
rechecks source bytes on a cold family cache miss and exact bytes on warm hits.
Source or pose mismatches use the component's default chart.

Two immutable, padded source rectangles conservatively cover every complete
wing primitive. A composed cell can be omitted only when each rectangle is
wholly rejected by one of that cell's existing planes. Closed point/edge contacts
and exterior domains remain eligible. Before rendering a cold family, every
decoded triangle must fit completely in one rectangle; having its vertices
scattered across the union is insufficient. Family identity participates in
cell, retargeting and topology caches, and a synchronous scratch context leaves
deferred draw snapshots unchanged. This does not expand the existing memory
budgets or change pose-cache eligibility itself.

This is a bounded surface/detail mapping, not an inferred volumetric rig.
Arbitrary concave side/underside attachments are not automatically inferred.
The Hyrule roof and terrain use local bands below their upper floors; the terrain
band includes a reviewed inset around its slightly inward side walls. Their deep
body and other surfaces retain their existing coordinates. Randall is one flat
textured quad, so there is no front/back thickness to normalize. The generated
box and two wall primitives need no remapping. These policies do not remove pieces from the
editor or change their logical point constraints. A static source scan does not
establish behavior of undecoded animated/skinned geometry; native checks remain
necessary for those roots.

The renderer intersects source-chart and cage cells, composes their affine
maps, and uses the resulting Jacobian for normals. This retains the compact
cached vertex layout rather than adding anchor coordinates to every vertex.
An eligible rectangular detail band uses four identity exterior regions instead
of subdividing the unchanged body along every chart edge. Eligibility is based
only on the immutable chart; target changes cannot remove an existing bend.
Four bounded source-overlay plans retain ordered cage/chart cell pairs, keyed by
exact source coordinates and ordered triangles plus immutable chart and family
identities. Switching between a piece's default and family mapping restores those
pairs without repeating intersection searches; target-only drags update bounded
coefficients and fenced packets. The plans use 6,656 bytes of static storage,
publish only complete successful overlays or confirmed source-cell-cap refusals,
and clear on renderer invalidation. Cap refusals use the same exact source key,
so an old dense cage does not repeat an impossible overlay after each target
edit. Target-fold failures are never reused across changed targets.
Current-target fold checks still run. Identity profiles preserve the original path.
Two exact cage snapshots also retain successful triangle-affine calculations
across mapping switches in bounded static storage. Their keys include
active source and target coordinates and ordered topology. Source planes,
boundary strips, corners and current-target checks keep the original arithmetic;
failed or partial preparations never publish reusable entries.
The CPU topology budget is 1,245,184 bytes (1,216 KiB); the separate GX packet
budget remains 512 KiB. The additional 192 KiB of CPU capacity is funded by
sharing the editor's transaction-checkpoint and save-record scratch storage,
whose lifetimes do not overlap.
Indexed topology blocks can retain up to 1,008 emitted indices while keeping at
most 252 unique records (fewer for wider attribute layouts). This avoids copying
the same records into many short blocks. The internal header has a 16-bit
emitted count and 8-bit unique count; triangles, vertex order, attribute bits
and the fixed scratch-union size remain unchanged. This is a transient renderer
format, not a saved-stage change.
The single spatial grid retains its own exact source identity, including effective
fallback mode. A mapping switch that never queries the grid does not erase its
bins; the next query checks ownership before reuse. Lighting coefficients are
prepared per cell only when a normal is actually consumed, with the original
inverse-transpose arithmetic and invalidation on coefficient or bounds changes.
Normal-free artwork therefore avoids unused divisions without changing positions.
Cold clipping rejects a triangle only when its bounding box lies wholly outside
an existing cell plane. Shared profile-domain rejection is reused across that
domain's cells, retaining cell order, boundary ownership and the same clipping
math for every possible overlap. Retargeting flushes only changed geometry or
command storage behind the existing GPU fence.

At first binding, the runtime validates every collision segment against the
chart. For each changed cage it checks that composed artwork cells do not fold
or exceed the bounded cell table. Unsafe cases use the original mapping, so old
cards remain playable and undo can restore their geometry. Selection depends
only on the complete current cage and source identity: save/reload and clones
choose the same mapping. The effective profile participates in renderer cache
identity. Crossing the safety boundary can change artwork attachment; it never
silently folds the mesh or changes logical controls. Ordinary unchanged draws
reuse the cached decision.

Native validation retains four owned cage values and their results. Reuse
requires matching counts, every active source/target point, and ordered triangle
indices; it never relies on a caller's address. Two owned source certificates
also retain checked source coordinates, ordered triangles and their edge list.
Changing targets can reuse that exact source coverage proof, while every new
target still receives finite-coordinate, fold, exterior-cell and intersection
checks. Edge bounds are calculated once before pairwise rejection. This lets
the solver, model storage and runtime apply reuse unchanged work without
relaxing validation or retaining borrowed pointers.

A collision batch owns its cage and prepares cell coefficients once. Segment
preflight retains the selected cell for the final write, preserving atomic
failure and the original directed source-edge cut order. Even reversed copies
of an edge remain in that order because nearly parallel floating-point
intersections can differ at the cut tolerance.

Version-1 cages do not retain authored/helper provenance for interior points.
Stretch treats their unknown controls as authored and keeps them fixed. Preserve
retains its previous visibility policy: old hidden interior supports may relax,
while original outline vertices and visible grips remain fixed. New generated
supports retain explicit helper roles through save and reload; actual outline
vertices and visible grips override those roles. Stretch first moves only the selected control;
after a refused edit it may adjust explicitly marked off-outline helpers or
repair an artificial diagonal while keeping every other authored control fixed.
It can still refuse an upward move into an unmarked legacy outer cap. Preserve
allows newly generated hidden caps to follow. Neither mode can recover missing
provenance for old authored interior controls.

## Deleting added controls

Delete an added point with **Z+Y** in the controller editor, or **Delete Point**
in the browser Shape inspector (**Delete/Backspace** also works). The controller
deletes a selected reflected pair atomically. Required cage corners and original
imported collision vertices remain protected; deleting a deformation control
does not erase the source collision topology or its surface-type overrides.

The affected triangles are retriangulated in both source and target space.
Surviving controls keep their exact coordinates. In thin Preserve mode the whole
source column is removed, including its hidden thickness supports, so a removed
peak or valley does not leave the underside behind. This rule also includes any
manually added non-original control in that same column; Stretch removes only
the selected control. On thick Preserve pieces, deletion also removes hidden
supports from the selected source section if leaving them would prevent a valid
replacement surface. It tries the nearest supports first and stops as soon as
deletion is valid. Other visible controls and original vertices are retained.
All surviving controls keep their current positions; removing one point does
not undo earlier movements of others. Stretch retains legacy controls without
helper provenance. Preserve retains its existing hidden-support deletion policy
and the intentional thin column operation described above. That column coupling
includes a corresponding authored or legacy underside control; Stretch does not apply it.

Deletion is one undoable edit. If no valid source/target triangulation exists,
the original shape and history remain unchanged. Deletion remaps saved helper
indices with the surviving controls. A deletion only rebuilds topology during
editing, not during gameplay.

## Browser and authoring files

Choose **Reshape** or press `R`, select one piece, and click on the
canvas to add a control on its nearest outside edge (the editable top floor for
protected bases). A preview marks the snapped
location. Drag a control to move it; dragging from an insertion starts relative
to that snapped location. The Shape inspector's **Preserve / Stretch** buttons
choose the deformation behavior. Preserve shows logical and authored
cage-boundary controls while hiding interior supports; Stretch also exposes
unmarked interior controls. Explicitly marked off-outline helpers stay hidden
in both modes.
Arrow keys nudge the selected control, with
a stable rest shape for a repeated nudge sequence. Undo/Redo retain the full
control mesh. Reset shape restores the unwarped instance. Duplicate
copies the field independently. Component-format JSON stores `shape` beside
`transform`; block-format JSON stores it beside `x`, `y`, `width` and `height`.
Both normalizations preserve it, including repeated build normalization and
decoded card imports. Shape edits do not move movement-route endpoints.

## Controller editing

Select one piece and press **R+Y** to enter Reshape. **Left/Right** selects a
control; hold **A** and use the stick or D-pad to move it. **X** adds a control
at the closest collision-outline edge, and **Y** resets the shape. **L+B/R+B** undo/redo,
**B** cancels the current drag or returns to the canvas, and **Start** saves
and plays. **Z+Down** opens the on-screen controls; in point controls, **Y**
switches **Preserve Shape / Stretch**, and **B** closes help. The header shows
the active behavior. Outside help, Y still resets the shape. Held-point D-pad
steps are 1 unit, 0.25 with L, or the next 5-unit boundary with R.

In the in-game editor, **R+X** adds a mirrored pair of edge controls. Existing
controls are reused, and a centerline control is added only once. **R+A** grabs
a point and its existing counterpart; release R while continuing to hold A
to drag both at normal speed. A plain A grab moves just the selected visible point;
Preserve also moves its underside section on thin platforms. Every other
visible control stays fixed in either mode. Paired placement does not force
later paired grabs. **R+Left/Right** selects the
corresponding pair while cycling controls. Both selected controls are amber;
holding R shows both prospective insertion locations. If a counterpart is
missing, the editor reports "No matching mirror point" and leaves the shape
unchanged instead of creating it during selection.

Pairing uses immutable source coordinates `(1 - source_x, source_y)` about the
piece's local vertical centerline, before rotation or scale. A paired drag
applies opposite local horizontal displacement and equal vertical displacement.
This preserves an existing asymmetric deformation without snapping it on
selection. A source-centerline control stays single and paired dragging moves
it only vertically. The relationship survives save/reload through the existing
source coordinates. Pairing does not require additional format metadata. Pair insertion
and movement validate both controls together, reject the whole operation on a
fold or capacity limit, and participate in one undo/cancel transaction. The
pairing shortcuts apply to the controller editor; both editors offer Preserve
and Stretch.

Imported collision vertices appear as handles. Protected bases expose only
editable top-floor vertices; other pieces also expose underside and inner-ledge
corners. Their normalized source positions and reciprocal mirror associates are
cached once per selected source definition. Handles remain virtual until an
accepted move needs them: entering, selecting or holding without movement does
not allocate a shape, change artwork or dirty the stage. The first move inserts
all original source controls and preserves the old field before applying the delta.
Virtual handles do not count toward the 64-control cage limit until materialized;
that total includes the four scaffold corners, inserted controls and prepared
supports. The source
outline can contain up to 512 unique vertices and 256 original segments.
Preserve hides off-outline supports; Stretch exposes unmarked saved off-outline
controls. Explicitly marked helpers stay hidden in both modes unless they lie
on the actual source outline. Overlapping virtual handles are suppressed. The existing
guard hides unchanged original bounding-box corners in either mode when a
source outline exists. **X/R+X** projects onto the actual piecewise-deformed source edge,
including its bends; a new reflected partner must also lie on that outline.
The source cage remains an internal deformation field, with its fold guards.
The rendered outline reuses live collision fragments. A one-entry insertion
preview cache compares the complete cage, source outline, cursor, scale metric
and mirror modifier; stationary previews reuse normalized results while screen
projection stays live. Source-outline reloads explicitly invalidate the cache.
Overlay construction snapshots camera projection, viewing matrix, viewport and
canvas scale once after camera updates, then projects each point with the native
near-plane adjustment and GX math. That context expires before the overlay
returns; input projection uses the normal live path.

While reshaping, **Z+X** toggles surface editing. **A** picks the nearest original
edge under the cursor; **Left/Right** cycles edges. **Up/Down** selects Auto,
Floor, Ceiling, Left Wall or Right Wall; **Y** restores Auto for that edge, and
**B** returns to point editing. The amber highlight includes every generated
fragment of the selected original edge. Overrides apply to the whole original
edge, not independently to each fragment created by an added control. Undo,
redo, independent duplication and save/reload retain the sparse overrides.

Auto preserves native defaults and the existing deformation classification.
Forced types use world-space directions and correctly orient the engine's
endpoints. Every generated fragment must have horizontal span for floors/ceilings
or vertical span for walls.
A geometry change that removes the span required by an override is refused
atomically. Restore Auto before flattening such an edge. Walljump still depends
on the fighter's normal walljump ability and approach/input conditions.
The engine also requires side contact (a wall hug), not just collision push.
At shallow angles, the fighter's top or bottom may touch first, so assigning
a wall type alone does not guarantee a walljump. The override changes surface
classification while retaining Melee's contact and movement rules.
Original neighbor provenance is retained; reversed endpoint connections are
disconnected rather than joining unrelated surfaces by proximity.

Browser card import and CLI conversion preserve manual types in the optional
item-level `collisionKinds` field, in both component and block documents:
`[{"source": [[0, 1], [1, 1]], "kind": "left_wall"}]`. Kinds are `floor`,
`ceiling`, `left_wall`, and `right_wall`; absence or an empty array means Auto.
The unordered endpoint pair identifies the immutable original edge in the same
normalized local coordinates as shape sources, before deformation or transform.
These are not package line numbers: direction partitions can reorder those
numbers after rotation, insertion, deletion, or rebuilding a stage.

Import reads the exact package matching the card's SHA-1, from current build
output or retained package history, to translate saved line IDs. Compilation
resolves each endpoint pair to exactly one current source edge within 1e-5;
missing, foreign, ambiguous, duplicate, or invalid-span assignments are refused.
No nearest-edge guess or automatic type substitution is made. Missing original
build data blocks import with an explanation, leaving the card unchanged.
Browser editing, duplicate, undo and save preserve the field independently;
the Surface inspector reports the imported count. Type editing remains in-game.

Entering and leaving Reshape preserves the current camera position and zoom.
Selecting, moving, adding, resetting and undoing points never reframe the view.
Hold **L+R** to pan/zoom explicitly, or press **X** while holding them to return
to the fitted entry view.

The runtime splits collision and artwork at shape-cell boundaries. It warps
each instance's current animated pose, including scenery owned by that piece,
before applying its regular transform and movement. Shared source meshes stay
unchanged. There are up to 64 controls per piece; a complex source component
must also fit its 256-segment reshaped collision allocation. An edit that
exceeds a limit or would fold the shape is refused without losing the previous
valid state.

### Controller snapping

Snapping is a session preference, enabled initially. In **Z+Down** controls,
**X** toggles it; **L** temporarily bypasses magnets and slows the cursor.
D-pad nudges and L/R fixed-angle rotation remain exact. This changes neither
stage/card formats nor browser controls.

Point placement recognizes the selected piece's actual straight surface runs,
their endpoints, midpoints and quarter points, plus its local centerline.
Point dragging can align with other controls while excluding the moving mirror
pair. Body/group and draft placement use bounding-box centers/edges and actual
source-floor midpoints and quarters; underside wall fractions cannot steal
placement above a floor. Point editing still recognizes every surface kind.
Continuous rotation recognizes world axes and parallel
surfaces modulo 180 degrees. A selected piece uses its longest original floor
run as the moving reference, latched for the gesture; uncommitted drafts use
their local X axis. Original source kind prevents the reference changing merely
because rotation reclassifies a floor as a wall.

`grcustomeditsnap.inc` keeps raw analog intent separate from the snapped result,
so continued motion leaves a magnet. Thresholds are seven screen pixels and
three degrees for acquiring a reference, not a guaranteed lock range. Continued
rotation can select a closer surface angle; releasing the stick retains the
accepted result. Entry/selection and zero-motion grabs do not alter geometry.
Guides identify the accepted reference, using separate moving anchors for each
axis; rejected edits retain the existing transactional rollback.

The runtime geometry iterator reads installed collision positions and merges
only connected, collinear fragments of the same original edge and owner.
Real bends remain distinct. It performs no allocation, cage validation or
repartitioning; source ownership maps consume 644 bytes of static storage.
The model's bounded provider loop covers every supported runtime line slot.
Snapping does not change the renderer cache or its lifetime rules.

Editable Bézier/curve handles are deferred. The existing field and native
collision are piecewise linear; persistent tangents would require coordinated
model, collision, artwork, history and serialization work. A later sampled arc
tool could bake bounded ordinary controls, but must independently prove fold,
capacity, contact and continuous-drag behavior.

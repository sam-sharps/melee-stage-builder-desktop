# Terminal V2 playable originals

These assets come from Super Smash Bros. Terminal V2, the version shown in
Sam's linked V2 trailer. This is distinct from the newer V3 download and its
smaller custom-stage roster.

- Source: https://gamebanana.com/mods/647863
- V2 download: https://gamebanana.com/dl/1653162
- Source ISO SHA1: `f7aa32aa4c7fe1371acec85fcb0ac5c3a3108a58`
- Source ISO SHA256: `ca80c43171da00cba8fcfb8fd622d7e6214483dfc264eb8e63e3c2a6fdb0010d`

The stage archives and `MxDt.dat` are byte-for-byte source files. Their hashes
and installed names are pinned in the parent catalog. `stage-catalog.json` is
produced by `tools/mex_stage_catalog.py`, restricted to the three curated source
IDs. The thumbnails are ordinary paused source-match captures, not generated
artwork. The source ISO and original capture evidence remain in the ignored
`.runtime/terminal-review-2026-10-19/` directory.

| Stage | Source ID | DAT | Runtime host | Source music |
| --- | --- | --- | --- | --- |
| Vaporwave | 75 | `GrVw.dat` | Battlefield, 36 | Shploink Overdose |
| Gerudo Valley | 78 | `GrGv.dat` | Dream Land, 28 | Gerudo Valley (SR), Gerudo Valley (3DS) |
| Terminal Battlefield skin | 36 | `GrNBa.dat` | Battlefield, 36 | Battlefield (SSF2), Battlefield, Metal Battle |

Vaporwave and Gerudo Valley are playable native originals. Terminal Battlefield
is an alternate skin on the existing Battlefield tile; its collision, stage
parameters, scale and complete landmark mapping are exact retail matches. Its
source descriptor remains correctly classified as a stock-slot replacement.
Explicit curated installation metadata allows that descriptor through the same
loader used for new source slots. Radical Highway is not an exact Battlefield
layout and is not included as a skin.

No editable reconstruction or portable component is advertised by these
entries. The whole DAT scene, collision, lighting, materials and animation data
remain intact. All three use the fingerprinted `MxDtTerm.dat` companion. Source
playlist IDs remain local to that companion; the editor also registers their
tracks under distinct global IDs 139–142 so they can be selected safely without
colliding with Akaneia's music. The Battlefield skin keeps the source 75/50/50
weights, including the two unchanged retail tracks. The longer SSF2 source
filename is installed as `ExTermBF.hps` for the runtime path limit.

## Native callback boundary

Vaporwave uses all seven Battlefield callback rows and the normal native
creation order. Gerudo's MxDt table stores only the first six Dream Land rows,
but its native factory still uses all nine retail rows. A cold original-source
match was saved and inspected on October 19: active map IDs are 0, 1, 3, 4, 5,
6, 7 and 8. Map 8 is an invisible actor controller created with an empty root;
it is valid even though the DAT declares only eight visible model descriptors.

The adapter copies/remaps Gerudo's six stored rows and explicitly appends the
three linked native actor rows before guarding callbacks. It never reads the
following source table as if it belonged to Gerudo. Explicit native functions
also prevent a custom Dream Land motion-template patch from replacing the
imported original's actor callbacks. The native creation order is preserved.

Gerudo's source `yakumono_param` is filled with `0x7FFFFFFF`, giving very long
actor timers and NaN wind parameters. Do not advertise an active Dream Land
wind hazard from the inherited callback family alone. Source runtime evidence
is in `.runtime/terminal-imports-2026-10-19/gerudo-source-runtime.json`.

The source inspection and host tests establish data/adapter contracts, not
final in-game acceptance. Exact built-ISO proof belongs in the task's runtime
report and the project handoff after testing.

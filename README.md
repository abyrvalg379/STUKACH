# STUKACH

![STUKACH](screenshots/stukach_cover.png)

[![Smoke](https://github.com/abyrvalg379/STUKACH/actions/workflows/smoke.yml/badge.svg)](https://github.com/abyrvalg379/STUKACH/actions/workflows/smoke.yml)

Pipeline asset validation addon for Blender.

*Документация на русском: [README.ru.md](README.ru.md)*

**Blender 4.2+ (tested on 5.3) · v1.9.2

**Demo:** [STUKACH_demo.mp4](https://github.com/abyrvalg379/STUKACH/releases/latest/download/STUKACH_demo.mp4) — a full validation run on a test asset: RUN, findings in the panel, per-issue fixes (25 s).

[![STUKACH demo](docs/demo.gif)](https://github.com/abyrvalg379/STUKACH/releases/latest/download/STUKACH_demo.mp4)

### Compatibility

Supported: **Blender 4.2 LTS and 5.3** — both are gated by the [CI smoke matrix](https://github.com/abyrvalg379/STUKACH/actions/workflows/smoke.yml) (Ubuntu + Windows) on every change. Blender API breaking changes are handled with a **major version bump**; intermediate versions are best-effort but not tested. Questions and feedback: [Discussions](https://github.com/abyrvalg379/STUKACH/discussions).

---

## Installation

Download `STUKACH.zip` from the [latest release](https://github.com/abyrvalg379/STUKACH/releases/latest).

**Option 1 — Drag & Drop:**
Drag `STUKACH.zip` into the Blender viewport.

**Option 2 — Menu:**
Edit → Preferences → Get Extensions → ⚙️ → Install from Disk → select `STUKACH.zip`

**Option 3 — Manual:**
Copy the `STUKACH` folder into `scripts/addons/`, then enable in Preferences → Add-ons.

The **STUKACH** tab appears in the N-Panel (View3D and UV Editor).

---

## Quick Start

1. Open the **STUKACH** tab in the N-Panel
2. Click **▶ RUN STUKACH**
3. Select objects in the viewport or use **Scene** / **Collection** scope buttons
4. Enable checkers — status dots show results (green ✓ / yellow / red)
5. Click **Sel** to select problem elements in Edit Mode

---

## Check Categories

42 checks in 7 categories, plus the scene-level **Scene Units** check (no checkbox in the grid). The **Hierarchy Validator** is a separate subsystem with its own Scan — 10 structural rules (2 ERROR + 8 WARNING; object naming is the NAMING category's job), not counted here.

### TOPOLOGY
| Check | Severity | Description |
|---|---|---|
| Non Manifold | BLOCKER | Edges shared by more than 2 faces |
| Boundary Edges | INFO | Edges with only 1 connected face |
| Isolated Verts | WARNING | Vertices with no connected edges |
| Duplicate Verts | BLOCKER | Coincident vertices within one connected shell (0.01mm) — different shells touching are intentional and not flagged |
| Face Aspect Ratio | INFO | Quad edge ratio exceeding threshold (default 6:1) |
| Triangles | INFO | Tris outside deformable/subdiv zones |
| Ngons | BLOCKER | Faces with more than 4 vertices |
| Poles | INFO | N-poles (3 edges), E-poles (5+ edges) |
| Zero Area | BLOCKER | Degenerate faces with near-zero area |
| Z-Fighting | BLOCKER | Coplanar overlapping geometry |
| Lamina | BLOCKER | Zero-thickness faces folded onto themselves |
| Zero Length Edges | BLOCKER | Edges of near-zero length (below 1e-8) |
| Starlike | WARNING | Non-starlike faces: self-intersecting outline, or the centroid cannot see the whole boundary (Maya `isStarlike` parity) |
| Sharp Edges Not Hard | WARNING | Edges with a dihedral angle ≥ 30° that are NOT marked sharp — only the missed ones are flagged |

### TRANSFORMS
| Check | Severity | Description |
|---|---|---|
| Non Applied Transform | BLOCKER | Rotation not zeroed (freeze transforms needed) |
| Scale | BLOCKER | Scale not (1,1,1) |
| Origin at Zero | INFO | Object pivot not at world origin |
| Modifier Stack | WARNING | Unapplied modifiers (only Armature excluded) |
| Uncentered Pivots | INFO | Pivot further than 5% of the bbox diagonal from the bbox center |
| Parent Geometry | WARNING | Object parented under another mesh object |

### SYMMETRY
| Check | Severity | Description |
|---|---|---|
| Symmetry X / Y / Z | INFO | KD-tree mirror vertex lookup |

### UV
| Check | Severity | Description |
|---|---|---|
| Single Set | WARNING | Mesh must have exactly 1 UV map |
| Overlap | BLOCKER | UV island intersection detection |
| Micro Shell | WARNING | UV islands smaller than ~6px at 2048 |
| Texel Density | INFO | TD in px/cm with target and tolerance |
| Stretch | WARNING | UV angle distortion (ZenUV algorithm) |
| Padding | INFO | Shell-to-shell and tile-border spacing |
| UDIM Bounds | BLOCKER | UV islands crossing UDIM tile boundaries |
| UV Material UDIM | BLOCKER | Different materials on the same UDIM tile |
| Missing UVs | WARNING | Faces without UV mapping (no UV layer, or all loops at 0,0) |

### NAMING
| Check | Severity | Description |
|---|---|---|
| Obj Naming | WARNING | Object names must match naming policy |
| Col Naming | WARNING | Collection naming validation |
| Mat Numbering | WARNING | Catches `.001`, `.002` material suffixes |
| Mesh Data Name | WARNING | Mesh datablock must not keep auto names (`Mesh.101`) — one-click rename to `<object>_mesh`, suffix configurable |
| Duplicated Names | BLOCKER | Exact object name used by more than one object (linked-library collisions) |
| Trailing Numbers | WARNING | Object name ends with digits (`Cube.001`-style leftovers) |

### MATERIALS
| Check | Severity | Description |
|---|---|---|
| Mat Suffix | WARNING | Materials must end with `_mat` |
| Mat Assignment | BLOCKER | No unassigned material slots |
| Missing Textures | BLOCKER | Linked texture files must exist |

### CLEANUP
| Check | Severity | Description |
|---|---|---|
| Unused Data | WARNING | Orphaned data blocks |

---

## Severity Levels

| Level | Meaning |
|---|---|
| 🔴 BLOCKER | Asset cannot be delivered — must fix |
| 🟡 WARNING | Requires artist decision — review needed |
| 🔵 INFO | Awareness only — no status impact |

---

## Features

- **Live Mode** — checks re-run automatically as you edit, no manual re-run
- **Face Orientation** — Blender's built-in normals overlay, toggled from the panel
- **Check Presets** — native dropdown; save check sets + naming rules as files, share with the team
- **Default Preset** — star a preset in the Presets row; the first validation of a new scene offers once to apply it (apply / validate without / cancel); scenes saved before 1.9.0 are never prompted
- **Check Search** — filter field in the Pipeline Checks grid: a substring narrows the list, X clears; naming groups match by group or check name
- **Skip Hidden Objects** — preference (Checks → Scene / Collection Scope): objects hidden in the viewport are not queued for validation; a 10k assembly runs 2.5 s → 0.2 s
- **Check Help «?»** — on any finding row, opens the check description with severity and category
- **Next Issue** — one button jumps to the next problem object and frames it
- **Copy Summary** — validation report to the clipboard in one click
- **Health Strip** — per-category colored status dots in the score block
- **Progress Bar** — segmented bar while Scene/Collection validation runs
- **GPU Overlays** — colored face fills, edge outlines, and vertex markers in 3D viewport
- **X-Ray Overlay** — toggle in the checks box; when off, solid walls occlude overlay marks on far-side geometry instead of showing them through the mesh
- **UV Editor Overlays** — highlighted shells in the Image Editor
- **Select in Edit Mode** — click Sel to select problem geometry
- **Coordinator Mode** — filtered view showing only BLOCKER + WARNING checks
- **Coordinator Workstation Flags** — «Start in Coordinator Mode» opens the panel in coordinator view on addon/file load; «Coordinator Lock» hides all fix actions in Coordinator Mode (curator reviews and reports, artist fixes)
- **Export Reports** — JSON, CSV, HTML formats
- **Pre-flight Export** — FBX and USD validation before export
- **Checkpoints** — save and restore validation state
- **Ignore System** — suppress individual checks per object
- **Hierarchy Validator** — pipeline structure scan (asset roots, functional layers, `_grp` groups, orphan detection); one flat problem list grouped by asset root — a clean root is a single line and the Outliner stays the place for the full tree; rule rows expand per object with the Fix button on the row (add group suffix, renumber groups) plus connect orphans / create root / asset skeleton generator; auto re-scan in Live mode; per-node ignore; functional-layer whitelist and group suffix configurable in Preferences. In **Coordinator Mode** findings escalate the Asset Status — the hierarchy gate belongs to the acceptance stage, not to work-in-progress
- **Scene Units Check** — validates METRIC / METERS / scale 1.0
- **Session Log + Debug Info** — addon diagnostics go to `%TEMP%/stukach.log`; one button copies a diagnostic snapshot to the clipboard (including disabled checks and categories)
- **Validator Signature** — reports are signed with the validator name (Preferences → Validator)
- **Mode-aware Reporting** — artist mode copies a compact summary, coordinator mode copies a formal verdict (READY / REVIEW / BLOCKED with fix-first sections)

---

## Screenshots

![Topology](screenshots/prev_topology.jpg)
![Transform](screenshots/prev_transform.jpg)
![UV](screenshots/prev_uv.jpg)
![Symmetry](screenshots/prev_symmetry.jpg)
![Naming](screenshots/prev_naming.jpg)

---

## Preferences

Access via Edit → Preferences → Extensions → STUKACH ⚙️

- **Colors** — per-check color swatches for overlays
- **Offsets** — face and point overlay offsets
- **UV Padding** — shell and tile border thresholds
- **UV Stretch** — angle distortion threshold (radians)
- **Texel Density** — texture size, target TD, tolerance
- **Face Aspect Ratio** — quad ratio threshold

---

## Author

**Maksim Kovalev**

---

## Report Issues

Found a bug? [Open an issue](https://github.com/abyrvalg379/stukach/issues/new?template=bug_report.md)

---

## License

GPL-3.0-or-later


---

## 🔗 Related Tools

| Tool | Description |
|------|-------------|
| [STUKACH](https://github.com/abyrvalg379/STUKACH) | Pipeline asset validator for Blender |
| [STUKACH_Maya](https://github.com/abyrvalg379/STUKACH_Maya) | Maya version of STUKACH — shared check semantics |
| [LAMPOCHKA](https://github.com/abyrvalg379/LAMPOCHKA) | Scene light manager |
| [Switch_UDIM](https://github.com/abyrvalg379/Switch_UDIM) | Single ↔ UDIM texture switcher |
| [FLOMASTER](https://github.com/abyrvalg379/FLOMASTER) | OCIO launcher for DCC apps |
| [FILTER](https://github.com/abyrvalg379/FILTER) | Toggle visibility/selection by type, name, collection + bulk modifier management (apply, remove, diff) |
| [KARUSELKA](https://github.com/abyrvalg379/karuselka) | Fast camera turntable rig: orbit or object spin |

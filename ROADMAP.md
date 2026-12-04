# STUKACH — Roadmap

> Политика версий до 2.0: небольшие частые релизы, фокус на удобстве и
> комфорте работы; попутно — поиск и фикс багов.  ИИ — отдельная большая
> тема, внедряем постепенно, когда созреет.

## v1.8.1 — готово в main, ждёт релиза
Category switches in Preferences, category issue counters, Next Issue hotkey
(Shift+N, toggleable), stale-badge fix, crash fix (Live + Auto Merge modal
guard), Sel context fix, Hard Edges: angle threshold knob (default 60) +
bevel-aware + custom-normals skip, Blender 4.2+ support, manuals v1.8.0.

## v1.8.2 — комфорт
- **HUD in the viewport**: validation status (`WARNING · 3B / 12W`) and, on
  focusing a finding (Sel / Next Issue), **what the finding is** — check name,
  count, object — because small defects are hard to see even with overlays.
- **Auto-advance after Fix**: a successful fix jumps to the next issue
  (toggleable) — long fix lists become Fix / Fix / Fix.
- **Status-bar report** when RUN completes ("STUKACH: 5 issues in 38 objects").
- **Profiles in Preferences > Checks**: quick buttons ("All", "Modeler" =
  Topology + Transforms) driving the category switches in one click.

## v1.9.x — панели и масштаб
Implemented in main (unreleased — the release number waits for the author):
- **Check search field**: filters the check grid rows across categories
  (case-insensitive substring on the check label); while active it overrides
  collapse so matches show without clicking through; "X" clears it.
- **"?" on a finding** opens the checker's entry — the same class docstring
  the generated `docs/CHECKS.md` reference uses (severity · category · what
  it looks for).  Works offline, cannot drift from the code.
- **Skip hidden objects** (Preferences → Scene / Collection Scope, default
  OFF): Scene/Collection runs don't queue viewport-hidden objects (outliner
  eye, monitor icon, disabled parent collection).  hide_render is ignored on
  purpose — an object hidden only from the camera still belongs to the asset;
  explicit selection is never filtered.  Measured on synthetic assemblies of
  one-quad objects (90% hidden), full RUN path: 10k — 2.5s → 0.2s (x12),
  10001 → 1001 tracked; 100k — 30.9s → 1.9s (x16), 100001 → 10001 tracked.
  The extremes are survivable: 100k objects validate in ~31s with the
  snapshot engine, no scene-check blowup.
- **Default preset**: one preset marked as default (star in the Presets row).
  At the FIRST validation run of a scene a one-time dialog offers to apply it
  — never silently ("everything turned red after the update" is a
  release-notes generator).  The dialog is the only way the default preset
  enters a scene: OK applies + validates, unchecking validates without it,
  Cancel aborts.  Scenes saved before the feature never prompt (load_post
  legacy guard).
- **Disabled checks / categories in Debug Info** — complement of the active
  list plus prefs category switches; check keys only, same public-safe
  contract as the log name masking.

Retired entries (already shipped):
- Objects panel redesign — done 2026-09-26 (author-approved By-Type rows).
- Checker reference generated from the registry — `docs/CHECKS.md` + CI
  freshness gate (core stage 3c).
- Blender compatibility policy in README — already in both READMEs
  (4.2 LTS + 5.2, CI matrix is the gate, API breaks = major bump).

## Hierarchy redesign — one scan, one flat list (planned)
The hierarchy block grew features across three phases (stale badge, per-root
tree, rule aggregation, per-node ignores, five fix buttons, skeleton
generator) and became hard to follow: two display modes, a full node tree
that duplicates the Outliner, naming findings double-counted with the
NAMING category, and a fix-button row that lives apart from the list.
Redesign, mockup first:
- **One display mode** — the list always shows problems only; the full node
  tree is gone (the Outliner already shows structure).
- **Per-root sections** — each asset root is a section with its issue rows;
  a clean root is a single line with a checkmark; "not connected to any
  root" stays as its own section.
- **Anti-wall-of-text kept** — inside a root, findings collapse into rule
  rows ("Missing group suffix ×5 · samples") that expand per object; the
  Fix button sits on the rule row, where the problem is ("Create root" on
  the no-root finding, "Connect" on the orphans section).
- **Naming rules leave the hierarchy** (forbidden chars, .001 numbering,
  default DCC names, lowercase — already the NAMING category's job); the
  9 structural rules remain.
- **Skeleton** moves to the block header — it generates, it doesn't fix.
- Unchanged underneath: scan API (HierarchyResult), per-node ignores,
  stale detection, Live auto-scan, reports, Next Issue, coordinator gate.

## Inter-object Z-fighting — open semantic question
Exact duplicates and overlapping-face pairs are caught (KD-tree centroid
pass).  Strictly parallel planes with a small offset are NOT, and cannot be
without false positives: panel lines and decals are legitimately coplanar.
The fix is semantic, not algorithmic — and not binary: the practical
default is **both, in the same preset** — a tolerance knob plus a decal
whitelist rule (material / name pattern).  The user then decides with one
preset, not with an architecture switch.  Either way, document the
limitation honestly in the checker's help.

## v2.0 — STUKACH AI (локальный Ollama) — когда созреет
Principles: validation stays deterministic; the AI explains, plans and
propagates — the human approves; everything local (localhost), zero telemetry;
every AI-assisted edit is previewable and one-shot undoable.

- **A. Advisor** — "Explain this finding" on every finding row: a structured
  prompt (check, severity, counts, metric, object stats) to a local model,
  the answer streams into a floating panel.  Read-only, no geometry access.
- **B. Chat with context** — "build a fix plan from this report", questions
  about rules, thresholds and the manual, grounded on the check registry.
- **C. Fix propagation — "do the same elsewhere"**:
  1. the artist fixes one defect manually in Edit Mode;
  2. STUKACH captures the fix as a before/after BMesh diff (elements moved /
     merged / deleted / dissolved);
  3. similar findings are matched (same check + local topology similarity,
     LLM-assisted mapping between the fixed pattern and each candidate);
  4. the model produces a per-instance op plan; execution is deterministic
   bmesh ops with a preview list, per-instance accept/skip and one-shot
   undo.  AI plans, bmesh executes, the human approves.  Safety rails:
   a golden set of 20–30 real propagation cases as the regression gate, and
   a confidence threshold — below it the mapping is simply not offered
   (this separates "smart tool" from "roulette that occasionally wrecks
   a scene") — plus an **accept-rate metric** tracked from day one: the
   share of offered propagations the user accepts; below ~70% on the golden
   set = raise the confidence threshold or revisit the mapping, not ship.
- **Infra**: Ollama detection (localhost:11434, urllib — zero dependencies),
  model picker in Preferences, context builder over the check registry,
  streaming into the panel, graceful offline ("Ollama is not running").

## Community
- **Enable GitHub Discussions** (or a feedback issue template): ~100 users
  and zero issues is not a quality signal — unhappy users uninstall silently.
  Without a feedback channel we don't know the real failure modes.

## Transferability criterion (bus factor = 1 today)
The project is ready to hand over when: the core lives as a separate package
independent of both DCC layers, checkers are data in a registry (not spread
across DCC code), manuals are generated from the registry, both smoke
gates run without the author, **and checker regression = running the gate,
not knowing the author** — every checker has a fixture in the defect
garden, so a stranger changing a threshold sees the gate catch or miss it
without our context.  Two of these already hold; stukach_core + registry is
the path to the rest.  When custom user checkers eventually become a thing,
the entry point should be a Python API (class registration, like Blender
operators), not a DSL — don't freeze a format before real use cases exist.

## Maya
- Migrate the remaining legacy checks to the snapshot engine
- DCC-free `stukach_core` package (gate for the Houdini version)
- No Maya CI is planned (Maya in CI is not cheap); the testing strategy is:
  snapshot engine tested as pure Python, the DCC layer stays thin.

## Cross-DCC
- Houdini version: after `stukach_core` (MVP on FBX, USD phase 2)
- 3ds Max: adapter after the core extraction; cheap interim — a "Max-inbound"
  preset in the Blender version

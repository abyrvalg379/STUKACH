# -*- coding:utf-8 -*-
"""STUKACH headless smoke test - runs INSIDE Blender (-b).

Builds a synthetic "garden of defects" scene (one object per defect class),
runs all checkers, applies every fix operator, re-validates and asserts.
Also probes: checker/severity registry sync, hierarchy validator rules,
report export (JSON/CSV/HTML), Next Issue poll from Edit Mode, dead-object
purge, NaN-UV UDIM map. The per-check "no exceptions" gate is the stukach.log
scan at the end.

Prerequisite: the stukach extension is installed into a user resources dir
pointed to by BLENDER_USER_RESOURCES (see tests/run_smoke.py).

Exit code: 0 = all steps passed, 1 = at least one step failed.
Never returns through the normal interpreter teardown: Blender -b can hang
on exit on some setups (local Windows grable), os._exit is safe everywhere.
"""

import bmesh
import bpy
import importlib
import math
import os
import sys
import tempfile
import traceback

MOD = "bl_ext.user_default.stukach"

RESULTS = []


def step(name, fn):
    try:
        info = fn() or ""
        RESULTS.append((name, True, info))
        print(f"[SMOKE] PASS {name} {info}")
    except Exception as e:
        RESULTS.append((name, False, str(e)))
        print(f"[SMOKE] FAIL {name}: {e}")
        traceback.print_exc()


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ── Enable the extension ─────────────────────────────────────────────────────
import addon_utils

enable_info = addon_utils.enable(MOD, default_set=True, persistent=True)
if MOD not in sys.modules:
    # addon_utils.enable returns (mod, ) or None on failure depending on version
    raise SystemExit(f"cannot enable {MOD}: {enable_info!r}")

manager = importlib.import_module(MOD + ".manager")
core = importlib.import_module(MOD + ".core")
props_mod = importlib.import_module(MOD + ".properties")
ui = importlib.import_module(MOD + ".ui")
naming = importlib.import_module(MOD + ".naming")

StukachCheck = manager.StukachCheck
StukachCheckObject = manager.StukachCheckObject

prefs = bpy.context.preferences.addons[MOD].preferences
mc = bpy.context.window_manager.stukach_check_props

# ── Scene helpers ────────────────────────────────────────────────────────────


def bmesh_obj(name, build_fn):
    """Create a linked mesh object named <name> (mesh data <name>_mesh)."""
    me = bpy.data.meshes.new(name + "_mesh")
    bm = bmesh.new()
    build_fn(bm)
    bm.to_mesh(me)
    bm.free()
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def cube_bm(bm, size=1.0, loc=(0, 0, 0)):
    bmesh.ops.create_cube(bm, size=size)
    bmesh.ops.translate(bm, verts=bm.verts[:], vec=loc)


def add_mat(ob, name):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    ob.data.materials.append(m)


def ensure_uv(ob, name="UVMap"):
    return ob.data.uv_layers.new(name=name)


def counts(check_name):
    """check_name count per tracked object name."""
    out = {}
    for obj, mco in StukachCheck.objects.items():
        try:
            out[obj.name] = mco._checks[check_name].count
        except ReferenceError:
            continue
    return out


def max_count(check_name):
    return max(counts(check_name).values(), default=0)


def flush_validation():
    """Run the progressive-validation worker synchronously (timers don't tick
    while our script runs)."""
    guard = 0
    while StukachCheck._validation_queue and guard < 100000:
        StukachCheck._validation_flush()
        guard += 1
    expect(not StukachCheck._validation_queue, "validation queue not drained")


def revalidate():
    """Full re-validation: drop stale bmesh caches, rebuild StukachCheckObjects."""
    for mco in list(StukachCheck.objects.values()):
        mco._drop_cached_bm()
    StukachCheck.objects.clear()
    bpy.ops.asset_checker.validate_scene("EXEC_DEFAULT")
    flush_validation()


# ── Garden of defects ────────────────────────────────────────────────────────
# One object per defect class, each with a known expected diagnosis.


def make_garden():
    # ngons: a pentagon face (5+ verts)
    def _ngon(bm):
        pts = [(math.cos(2 * math.pi * i / 5) * 0.7,
                math.sin(2 * math.pi * i / 5) * 0.7, 0) for i in range(5)]
        bm.faces.new([bm.verts.new(p) for p in pts])

    ob = bmesh_obj("ngon_cube_geo", _ngon)
    add_mat(ob, "steel_ngon_mat")

    # zero_area: fully collinear quad (distinct verts, zero surface)
    def _zero_area(bm):
        for x in range(4):
            bm.verts.new((float(x), 0, 0))
        bm.verts.ensure_lookup_table()
        bm.faces.new(tuple(bm.verts))

    ob = bmesh_obj("zero_area_quad_geo", _zero_area)
    add_mat(ob, "steel_zeroarea_mat")

    # duplicate_verts: two triangles joined by a bridge edge into ONE shell,
    # with a coincident corner pair (a0/b0) that merge-by-distance must weld
    def _dup_verts(bm):
        a0 = bm.verts.new((10, 0, 0))
        a1 = bm.verts.new((11, 0, 0))
        a2 = bm.verts.new((10, 1, 0))
        b0 = bm.verts.new((10, 0, 0))  # coincident with a0
        b1 = bm.verts.new((11, 0, 0))  # coincident with a1
        b2 = bm.verts.new((11, 1, 0))
        bm.faces.new((a0, a1, a2))
        bm.faces.new((b0, b1, b2))
        bm.edges.new((a2, b2))  # bridge -> single connected shell

    ob = bmesh_obj("dup_verts_shell_geo", _dup_verts)
    add_mat(ob, "steel_dupverts_mat")

    # isolated vert: clean cube + one detached vertex
    def _iso(bm):
        cube_bm(bm, 1.0, (20, 0, 0))
        bm.verts.new((20, 5, 5))

    ob = bmesh_obj("iso_vert_cube_geo", _iso)
    add_mat(ob, "steel_iso_mat")

    # lamina: face whose contour repeats a vertex (zero-thickness fold).
    # bmesh refuses to build it, so go through from_pydata - that is also how
    # real-world lamina faces appear (imports / scripts).
    def _lamina():
        me = bpy.data.meshes.new("lamina_face_geo_mesh")
        me.from_pydata([(30, 0, 0), (31, 0, 0), (30, 1, 0)], [], [(0, 1, 2, 1)])
        me.update()
        ob = bpy.data.objects.new("lamina_face_geo", me)
        bpy.context.scene.collection.objects.link(ob)
        return ob

    ob = _lamina()
    add_mat(ob, "steel_lamina_mat")

    # zero-length edge: two coincident verts joined by an edge
    def _zero_len(bm):
        v0 = bm.verts.new((40, 0, 0))
        v1 = bm.verts.new((40, 0, 0))
        bm.edges.new((v0, v1))

    ob = bmesh_obj("zero_len_edge_geo", _zero_len)
    add_mat(ob, "steel_zerolen_mat")

    # starlike: strongly concave (dart) quad - the vertex-average centroid
    # must fall OUTSIDE the kernel, so the reflex vertex nearly touches the
    # opposite edge
    def _starlike(bm):
        pts = [(50, 0, 0), (52, 0, 0), (50.1, 0.05, 0), (50, 2, 0)]
        verts = [bm.verts.new(p) for p in pts]
        bm.faces.new(verts)

    ob = bmesh_obj("starlike_dart_geo", _starlike)
    add_mat(ob, "steel_starlike_mat")

    # non-applied transform + non-unit scale (transform-key driven checks)
    ob = bmesh_obj("unapplied_geo", lambda bm: cube_bm(bm, 1.0, (60, 0, 0)))
    ob.rotation_euler = (0.3, 0.0, 0.5)
    ob.scale = (1.5, 1.0, 1.0)
    add_mat(ob, "steel_unapplied_mat")

    # missing UVs: cube without a UV layer
    ob = bmesh_obj("no_uv_cube_geo", lambda bm: cube_bm(bm, 1.0, (70, 0, 0)))
    add_mat(ob, "steel_nouv_mat")

    # modifier stack: unapplied Subsurf
    ob = bmesh_obj("subsurf_geo", lambda bm: cube_bm(bm, 1.0, (80, 0, 0)))
    ob.modifiers.new("Subdiv", "SUBSURF")
    add_mat(ob, "steel_subsurf_mat")

    # sharp_edges_not_hard guard: smooth shading + sharp flags + custom
    # normals -> the check must SKIP (custom-normal driven shading), not flag
    def _sharp_custom(bm):
        cube_bm(bm, 1.0, (90, 0, 0))
        bm.edges.ensure_lookup_table()
        for e in bm.edges[:2]:
            e.smooth = False

    ob = bmesh_obj("sharp_custom_geo", _sharp_custom)
    me = ob.data
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    me.update()
    normals = [(0.0, 0.0, 1.0)] * len(me.vertices)
    me.normals_split_custom_set_from_vertices(normals)
    expect(me.has_custom_normals, "custom normals did not stick - guard probe invalid")
    add_mat(ob, "steel_sharp_mat")

    # unused data: empty vertex group + leftover custom attribute
    ob = bmesh_obj("unused_data_geo", lambda bm: cube_bm(bm, 1.0, (100, 0, 0)))
    ob.vertex_groups.new(name="empty_vg")
    ob.data.attributes.new("leftover_attr", "FLOAT", "POINT")
    add_mat(ob, "steel_unused_mat")

    # trailing numbers (.001/.002 leftovers).  DuplicatedNames itself is a
    # linked-library check - inside one .blend names are unique by design,
    # so it cannot fire here and is asserted clean in st_clean_probes.
    ob = bmesh_obj("prop_box.001", lambda bm: cube_bm(bm, 1.0, (110, 0, 0)))
    add_mat(ob, "steel_prop_mat")
    ob = bmesh_obj("prop_box.002", lambda bm: cube_bm(bm, 1.0, (112, 0, 0)))
    add_mat(ob, "steel_prop2_mat")

    # NaN UVs: UDIM map must survive non-finite UVs (tb3 gun01 regression)
    def _nan_uv():
        ob = bmesh_obj("nan_uv_cube_geo", lambda bm: cube_bm(bm, 1.0, (120, 0, 0)))
        add_mat(ob, "steel_nanuv_mat")
        ensure_uv(ob)
        uvs = ob.data.uv_layers[0].data
        nan = float("nan")
        for i, d in enumerate(uvs):
            if i < 4:  # first face only
                d.uv = (nan, nan)
        return ob

    nan_obj = _nan_uv()

    # UV overlap: every loop pinned to the same UV corner
    def _overlap():
        ob = bmesh_obj("uv_overlap_geo", lambda bm: cube_bm(bm, 1.0, (130, 0, 0)))
        add_mat(ob, "steel_overlap_mat")
        ensure_uv(ob)
        for d in ob.data.uv_layers[0].data:
            d.uv = (0.1, 0.1)
        return ob

    _overlap()

    # inter-object z-fighting pair: two planes that truly cross through
    # their centers (BVHTree.overlap needs a real intersection, and the
    # checker filters pairs whose face centroids are farther than 0.1 mm -
    # so the tilt is tiny and pivots at the plane center)
    def _plane(bm):
        v0 = bm.verts.new((-1, -1, 0))
        v1 = bm.verts.new((1, -1, 0))
        v2 = bm.verts.new((1, 1, 0))
        v3 = bm.verts.new((-1, 1, 0))
        bm.faces.new((v0, v1, v2, v3))

    ob = bmesh_obj("zf_bottom_geo", _plane)
    add_mat(ob, "steel_zf_a_mat")
    ob.location = (141, 1, 0)
    ob = bmesh_obj("zf_top_geo", _plane)
    add_mat(ob, "steel_zf_b_mat")
    ob.location = (141, 1, 0)
    ob.rotation_euler.x = math.radians(0.003)

    # exact duplicate - a Shift-D copy left in place: strictly parallel
    # planes never intersect, only the coincident-faces pass can see them
    ob = bmesh_obj("zf_dup_a_geo", _plane)
    add_mat(ob, "steel_zf_dup_a_mat")
    ob.location = (180, 1, 0)
    ob = bmesh_obj("zf_dup_b_geo", _plane)
    add_mat(ob, "steel_zf_dup_b_mat")
    ob.location = (180, 1, 0)

    # hierarchy fixture:
    #   asset_root (EMPTY, missing _grp suffix)
    #     wheels_grp (functional layer) -> brakes_grp (part group)
    #       brakes_01_geo / door_front_geo (parent_mismatch: base is "brakes")
    #   orphan_part_geo (loose mesh), base_1_geo (bad numbering EMPTY)
    #   hull_geo (mesh) -> body_geo (mesh under mesh)
    def empty(name):
        e = bpy.data.objects.new(name, None)
        bpy.context.scene.collection.objects.link(e)
        return e

    root = empty("asset_root")
    wheels = empty("wheels_grp")
    wheels.parent = root
    brakes = empty("brakes_grp")
    brakes.parent = wheels
    bw = bmesh_obj("brakes_01_geo", lambda bm: cube_bm(bm, 0.5, (150, 0, 0)))
    add_mat(bw, "steel_wheel_mat")
    bw.parent = brakes
    bd = bmesh_obj("door_front_geo", lambda bm: cube_bm(bm, 0.5, (152, 0, 0)))
    add_mat(bd, "steel_wheel2_mat")
    bd.parent = brakes
    orph = bmesh_obj("orphan_part_geo", lambda bm: cube_bm(bm, 0.5, (160, 0, 0)))
    add_mat(orph, "steel_orphan_mat")
    bad_num = empty("base_1_geo")
    hull = bmesh_obj("hull_geo", lambda bm: cube_bm(bm, 0.5, (170, 0, 0)))
    add_mat(hull, "steel_hull_mat")
    body = bmesh_obj("body_geo", lambda bm: cube_bm(bm, 0.4, (170, 0, 0.6)))
    add_mat(body, "steel_body_mat")
    body.parent = hull

    bpy.context.view_layer.update()  # fresh matrix_world for transform keys
    # Headless smoke has no active object; the addon's depsgraph callback
    # clears its state when context.object is None, which would defeat the
    # cross-RUN reuse path.  Give the scene an active object like a GUI run.
    bpy.context.view_layer.objects.active = bpy.data.objects["ngon_cube_geo"]
    return nan_obj


# ── Steps ────────────────────────────────────────────────────────────────────


def st_clean_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for block in (bpy.data.meshes, bpy.data.materials):
        for x in list(block):
            if x.users == 0:
                block.remove(x)
    expect(len(bpy.data.objects) == 0, "scene not clean")


def st_enable_checks():
    for cat in ("topology", "transforms", "symmetry", "uv", "naming",
                "materials", "cleanup"):
        expect(hasattr(prefs, "enable_" + cat), f"prefs missing enable_{cat}")
        setattr(prefs, "enable_" + cat, True)
    for key in manager._AC_CHECK_PROPS:
        expect(hasattr(mc, key), f"stukach_check_props missing '{key}'")
        setattr(mc, key, True)
    return f"{len(manager._AC_CHECK_PROPS)} checks enabled"


def st_registry_sync():
    expect(len(core.CHECK_TYPES) == 42,
           f"CHECK_TYPES has {len(core.CHECK_TYPES)} entries, expected 42")
    expect(set(ui.CHECK_SEVERITY) == set(core.CHECK_TYPES),
           "CHECK_SEVERITY out of sync with CHECK_TYPES")
    expect(set(props_mod._CATEGORY_OF) >= set(core.CHECK_TYPES),
           "checks without a category in CHECK_CATEGORIES")
    _probe = bmesh_obj("registry_probe_geo", lambda bm: cube_bm(bm, 0.5, (0, 50, 0)))
    add_mat(_probe, "steel_probe_mat")
    StukachCheck.objects.clear()
    mco = StukachCheckObject(_probe)
    expect(set(mco._checks) == set(core.CHECK_TYPES),
           "StukachCheckObject did not instantiate every checker")
    mco._drop_cached_bm()
    StukachCheck.objects.clear()
    bpy.data.objects.remove(_probe, do_unlink=True)
    return "42 checks, severity map and categories in sync"


def st_registry_dump():
    """Dump the checker registry as JSON for tests/gen_checkers_doc.py and
    the CI freshness gate.  Deterministic content: sorted keys, first
    docstring line only."""
    import json as _json
    adapter = importlib.import_module(MOD + ".core_adapter")
    dump = {}
    for key, cls in core.CHECK_TYPES.items():
        doc = (cls.__doc__ or "").strip().splitlines()
        dump[key] = {
            "severity": ui.CHECK_SEVERITY.get(key, "WARNING"),
            "category": props_mod._CATEGORY_OF.get(key, ""),
            "doc": doc[0].strip() if doc else "",
            "core_delegated": key in adapter.CORE_DELEGATED,
        }
    out = os.environ.get("STUKACH_REGISTRY_OUT") or os.path.join(
        tempfile.gettempdir(), "stukach_registry_dump.json")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        _json.dump(dump, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return f"{len(dump)} checks -> {out}"


def st_validate():
    garden_names = [o.name for o in bpy.data.objects if o.type == "MESH"]
    bpy.ops.asset_checker.validate_scene("EXEC_DEFAULT")
    flush_validation()
    tracked = len(StukachCheck.objects)
    expect(tracked == len(garden_names),
           f"tracked {tracked}, expected {len(garden_names)}")
    return f"{tracked} objects tracked"


def _expect_flag(name, minimum=1):
    expect(max_count(name) >= minimum,
           f"{name} not flagged (expected >= {minimum}, got counts {counts(name)})")


def _stamp_parts(obj):
    me = obj.data
    try:
        attrs = tuple((a.name, a.domain, a.data_type) for a in me.attributes)
    except Exception:
        attrs = ()
    return (
        tuple(s.material.name if s.material else "" for s in obj.material_slots),
        tuple((m.name, m.type, bool(m.show_viewport)) for m in obj.modifiers),
        tuple(g.name for g in obj.vertex_groups),
        attrs,
        (obj.parent.name, obj.parent.type) if obj.parent is not None else ("", ""),
        tuple(sorted(c.name for c in obj.users_collection)),
    )


def st_reuse_noop():
    """A second RUN on an unchanged scene must reuse the built objects and
    keep every count — the regression guard for cross-RUN reuse."""
    before = {obj.name: (id(mco), mco._stamp, _stamp_parts(obj))
              for obj, mco in StukachCheck.objects.items()}
    counts_before = {obj.name: {k: c.count for k, c in mco._checks.items()}
                     for obj, mco in StukachCheck.objects.items()}
    bpy.ops.asset_checker.validate_scene("EXEC_DEFAULT")
    flush_validation()
    expect(len(StukachCheck.objects) == len(before),
           "tracked set changed on a no-op RUN")
    bad = []
    for obj, mco in StukachCheck.objects.items():
        prev = before.get(obj.name)
        if prev is None:
            bad.append((obj.name, "new"))
            continue
        if prev[0] == id(mco):
            continue
        fresh = (StukachCheck._object_stamp(obj), StukachCheck._checkset_key(),
                 StukachCheck._scene_census())
        if prev[1] is None or mco._stamp is None:
            why = "no-stamp"
        elif prev[1][0] != fresh[0]:
            parts = [name for name, a, b in zip(
                ("mat", "mod", "vg", "attr", "parent", "coll"),
                prev[2], _stamp_parts(obj)) if a != b]
            why = "content:" + ",".join(parts) if parts else "content:mesh"
        elif prev[1][1] != fresh[1]:
            why = "checkset"
        elif prev[1][2] != fresh[2]:
            why = "census"
        else:
            why = "stored!=prev"
        bad.append((obj.name, why))
    expect(not bad, f"no-op RUN rebuilt: {bad[:6]}")
    counts_after = {obj.name: {k: c.count for k, c in mco._checks.items()}
                    for obj, mco in StukachCheck.objects.items()}
    expect(counts_before == counts_after, "counts changed on a no-op RUN")
    return f"{len(before)} objects reused, counts identical"


def st_defects_flagged():
    for name in ("ngons", "zero_area", "duplicate_verts", "isolated_verts",
                 "lamina", "zero_length_edges", "starlike",
                 "non_applied_transform", "scale", "modifier_stack",
                 "missing_uvs", "unused_data", "trailing_numbers",
                 "uv_overlap", "uv_single_set"):
        _expect_flag(name)
    return "15 defect classes flagged"


def st_clean_probes():
    """False-positive probes: healthy aspects must stay at zero."""
    for name in ("mat_assignment", "missing_textures", "duplicated_names",
                 "uv_udim_bounds", "sharp_edges_not_hard"):
        expect(max_count(name) == 0,
               f"{name} false positive: {counts(name)}")
    return "no false positives on clean probes"


def st_nan_uv():
    ob = bpy.data.objects["nan_uv_cube_geo"]
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    try:
        m = core.build_material_udim_map(ob, bm)
        info = f"map={ {k: len(v) for k, v in m.items()} }"
    finally:
        bm.free()
    return info


def st_zfighting_inter():
    StukachCheck._run_inter_object_z_fighting()
    a = counts("z_fighting")
    total = sum(a.values())
    expect(total >= 1, f"inter-object z-fighting not flagged: {a}")
    angled = a.get("zf_bottom_geo", 0) + a.get("zf_top_geo", 0)
    expect(angled >= 1, f"angled coplanar pair not flagged: {a}")
    dup = a.get("zf_dup_a_geo", 0) + a.get("zf_dup_b_geo", 0)
    expect(dup >= 1,
           f"exact duplicate (Shift-D in place) not flagged: {a}")
    return f"angled pair {angled}, duplicate pair {dup}"


def st_hierarchy():
    result = naming.HierarchyValidator.scan_scene(prefs=prefs)
    StukachCheck.hierarchy_result = result
    rules = {i.rule for i in result.issues}
    # structural rules only — naming rules belong to the NAMING category
    # (base_1_geo is a parentless EMPTY, so it classifies as an asset root
    # and fires multiple_asset_roots, not orphan_empty)
    wanted = {"missing_grp_suffix", "multiple_asset_roots", "orphan_mesh",
              "mesh_under_mesh", "parent_mismatch"}
    missing = wanted - rules
    expect(not missing, f"hierarchy rules not detected: {missing} (got {sorted(rules)})")
    naming_leftovers = rules & {"blender_numbering", "forbidden_chars",
                                "forbidden_base_name", "lowercase"}
    expect(not naming_leftovers,
           f"naming rules leaked into hierarchy scan: {sorted(naming_leftovers)}")
    # pipeline child-name forms (unit-level, pure regex — no scene needed):
    # <base>, <base>_NN, <base>_a, <base>_a_01, <base>_l / _r are legal
    pat = naming.HierarchyValidator.child_name_pattern("window")
    for legal in ("window", "window_01", "window_a", "window_a_01",
                  "window_l", "window_r"):
        expect(pat.match(legal) is not None,
               f"pipeline-legal name '{legal}' rejected by parent pattern")
    for bad in ("window_1", "window_001", "window_aa", "windowa_01"):
        expect(pat.match(bad) is None,
               f"illegal name '{bad}' accepted by parent pattern")
    expect(naming.HierarchyValidator.mesh_core("window_a_01_geo") == "window_a_01",
           "mesh_core did not strip the _geo suffix")
    # naming contract: the core of the name is free, the shape is
    # prefix + suffix; no policy suffixes = contract off
    cpol = {"object": {"required_prefixes": [], "required_suffixes": ["_geo"],
                       "positions": []}}
    creg, ctpl = naming.NamingContract.build(cpol, "object")
    for legal in ("wall_geo", "window_a_01_geo", "wing_front_l_geo",
                  "hero_tower_geo"):
        expect(creg.match(legal) is not None,
               f"contract rejected legal name '{legal}'")
    for junk in ("wall", "wall_mesh"):
        expect(creg.match(junk) is None,
               f"contract accepted junk name '{junk}'")
    expect(naming.NamingContract.build(
        {"object": {"required_suffixes": []}}, "object") is None,
        "contract must be off when the policy has no suffixes")
    expect(result.objects_scanned >= 10,
           f"hierarchy scanned only {result.objects_scanned} objects")
    eff = naming.hierarchy_effective_issues(result)
    expect(len(eff) >= len(wanted), "hierarchy_effective_issues empty")
    # the addon's own quarantine collection must pass its own naming rules:
    # an uppercase marker made col_naming flag itself (17 phantom findings)
    expect(naming.NamingMarker.COLLECTION_NAME ==
           naming.NamingMarker.COLLECTION_NAME.lower(),
           "quarantine collection name must be lowercase")
    mcol = naming.NamingMarker._find()
    if mcol is not None:
        pres = naming.get_active_policy(prefs)
        expect(not naming.NamingValidator.validate_collection(mcol, policy=pres),
               "quarantine collection must not flag itself")
    return f"{len(result.issues)} issues, rules {sorted(wanted)}"


def st_core_parity():
    """Stage-2 tranche 1: the vendored stukach_core, fed by the Mesh adapter,
    must agree with the addon's own checks on every garden object.

    The pure-geometry rules are self-computed in the core (lamina/starlike
    contours, all-zero UVs, scipy-free duplicate verts with shell filter)."""
    adapter = importlib.import_module(MOD + ".core_adapter")
    sck = importlib.import_module(MOD + "._core")
    enabled = {"triangles", "ngons", "zero_area", "poles", "boundary_edges",
               "isolated_verts", "zero_length_edges", "face_aspect_ratio",
               "lamina", "starlike", "missing_uvs", "duplicate_verts",
               "non_manifold", "symmetry_x", "symmetry_y", "symmetry_z",
               "duplicated_names", "trailing_numbers", "parent_geometry",
               "uv_single_set", "uv_udim_bounds", "uv_micro_shell",
               "uv_overlap", "uv_stretch", "uv_texel_density",
               "uv_material_udim", "scale", "non_applied_transform",
               "mesh_data_naming", "mat_suffix", "mat_numbering",
               "uncentered_pivots", "sharp_edges"}
    compared = 0
    objects = 0
    mismatches = []
    # scene-scope uv_padding: the batch of the same snapshots must agree with
    # the addon's cross-object pass that ran inside validate_scene (defaults
    # 4096/16/8 — the same numbers _run_global_uv_padding reads from prefs)
    pad_snaps = {}
    pad_addon = {}
    # the same scene context the real update cycle feeds the adapter with
    scene_names = {}
    for o in bpy.context.scene.objects:
        scene_names[o.name] = scene_names.get(o.name, 0) + 1
    for obj, mc_obj in list(StukachCheck.objects.items()):
        try:
            me = obj.data
            name = obj.name
        except ReferenceError:
            continue
        if me is None or getattr(me, "is_editmode", False):
            continue
        objects += 1
        par = obj.parent
        p_types = ["mesh"] if (par is not None and par.type == "MESH") else []
        snap = adapter.build_snapshot(me, node=name,
                                      parent_types=p_types,
                                      scene={"short_names": scene_names},
                                      world_matrix=tuple(
                                          c for row in obj.matrix_world
                                          for c in row),
                                      local_matrix=tuple(
                                          c for row in obj.matrix_basis
                                          for c in row),
                                      material_names=[
                                          s.material.name
                                          for s in obj.material_slots
                                          if s.material],
                                      rotate_pivot=tuple(
                                          obj.matrix_world.translation),
                                      custom_normal_driven=bool(
                                          getattr(me, "has_custom_normals", False)
                                          or any(m.show_viewport
                                                 and "smooth by angle" in m.name.lower()
                                                 for m in obj.modifiers)))
        pad_snaps[name] = snap
        pad_chk = mc_obj._checks.get("uv_padding")
        if pad_chk is not None:
            pad_addon[name] = pad_chk.count
        findings = {f.rule: f.count for f in sck.run_checks(snap, enabled=enabled)}
        # rule id -> addon checker key when they differ (the sharp_edges core
        # rule is detected by the sharp_edges_not_hard checker)
        CHECKER_KEY = {"sharp_edges": "sharp_edges_not_hard"}
        for rule in sorted(enabled):
            chk = mc_obj._checks.get(CHECKER_KEY.get(rule, rule))
            addon_count = chk.count if chk is not None else 0
            core_count = findings.get(rule, 0)
            compared += 1
            if addon_count != core_count:
                mismatches.append(f"{name}.{rule}: addon {addon_count} vs core {core_count}")
    pad_findings = {f.owner: f.count
                    for f in sck.run_scene_checks(pad_snaps, enabled={"uv_padding"})}
    for name, addon_count in pad_addon.items():
        compared += 1
        if addon_count != pad_findings.get(name, 0):
            mismatches.append(f"{name}.uv_padding: addon {addon_count} "
                              f"vs core {pad_findings.get(name, 0)}")

    # scene-scope z_fighting_inter: the legacy BVHTree pass ran inside the
    # update cycle — compare its per-object face sets and partner names
    # against the core (same threshold math: 0.0001 / scale_length)
    sl = bpy.context.scene.unit_settings.scale_length or 1.0
    zf_th = 0.0001 / sl
    zf_snaps = {}
    zf_legacy = {}
    for obj, mc_obj in StukachCheck.objects.items():
        try:
            name = obj.name
            chk = mc_obj._checks.get("z_fighting")
        except ReferenceError:
            continue
        if chk is None:
            continue
        snap = pad_snaps.get(name)
        if snap is None:
            snap = adapter.build_snapshot(
                obj.data, node=name,
                parent_types=(["mesh"] if (obj.parent is not None
                                           and obj.parent.type == "MESH") else []),
                scene={"short_names": scene_names},
                world_matrix=tuple(c for row in obj.matrix_world for c in row),
                local_matrix=tuple(c for row in obj.matrix_basis for c in row),
                material_names=[sl_.material.name for sl_ in obj.material_slots
                                if sl_.material],
                rotate_pivot=tuple(obj.matrix_world.translation),
                custom_normal_driven=bool(
                    getattr(obj.data, "has_custom_normals", False)
                    or any(m.show_viewport and "smooth by angle" in m.name.lower()
                           for m in obj.modifiers)))
        zf_snaps[name] = snap
        zf_legacy[name] = (frozenset(getattr(chk, "_inter_faces_idx", ()) or ()),
                           frozenset(getattr(chk, "_inter_object_names", ()) or ()))
    zf_findings, zf_pairs = sck.zfight.check_z_fighting_inter_scene(
        zf_snaps, threshold=zf_th)
    zf_core = {}
    for (owner, other), faces in zf_pairs.items():
        fset, onames = zf_core.get(owner, (set(), set()))
        fset.update(faces)
        onames.add(other)
        zf_core[owner] = (fset, onames)
    for name, (lfaces, lnames) in zf_legacy.items():
        cfaces, cnames = zf_core.get(name, (set(), set()))
        compared += 1
        if frozenset(cfaces) != lfaces or frozenset(cnames) != lnames:
            mismatches.append(
                f"{name}.z_fighting_inter: addon {sorted(lnames)}:{len(lfaces)} "
                f"vs core {sorted(cnames)}:{len(cfaces)}")
    expect(objects >= 10, f"core parity saw only {objects} tracked objects")
    expect(not mismatches,
           "core parity mismatches:\n    " + "\n    ".join(mismatches[:10]))
    return f"{objects} objects, {compared} rule comparisons"


def st_incremental_parity():
    """Stage-3: the incremental runner must reproduce the full evaluation.

    Cold pass (empty cache) and warm pass (every record present) are compared
    rule by rule against the core's plain run_checks and against the addon's
    own checkers on every tracked object.  The warm pass must be a total hit
    and the cache file must actually appear on disk."""
    import shutil
    adapter = importlib.import_module(MOD + ".core_adapter")
    runner = importlib.import_module(MOD + ".incremental_runner")
    sck = importlib.import_module(MOD + "._core")

    enabled = {"triangles", "ngons", "zero_area", "poles", "boundary_edges",
               "isolated_verts", "zero_length_edges", "face_aspect_ratio",
               "lamina", "starlike", "missing_uvs", "duplicate_verts",
               "non_manifold", "symmetry_x", "symmetry_y", "symmetry_z",
               "duplicated_names", "trailing_numbers", "parent_geometry",
               "uv_single_set", "uv_udim_bounds", "uv_micro_shell",
               "uv_overlap", "uv_stretch", "uv_texel_density",
               "uv_material_udim", "scale", "non_applied_transform",
               "mesh_data_naming", "mat_suffix", "mat_numbering",
               "uncentered_pivots", "sharp_edges"}
    CHECKER_KEY = {"sharp_edges": "sharp_edges_not_hard"}

    scene_names = {}
    for o in bpy.context.scene.objects:
        scene_names[o.name] = scene_names.get(o.name, 0) + 1

    prev_env = os.environ.get(runner.ENV_DIR)
    tmp = tempfile.mkdtemp(prefix="stukach_inc_smoke_")
    os.environ[runner.ENV_DIR] = tmp
    runner.reset()
    try:
        snaps, owners = {}, {}
        for obj, mc_obj in list(StukachCheck.objects.items()):
            try:
                me = obj.data
                name = obj.name
            except ReferenceError:
                continue
            if me is None or getattr(me, "is_editmode", False):
                continue
            par = obj.parent
            p_types = ["mesh"] if (par is not None and par.type == "MESH") else []
            snaps[name] = adapter.build_snapshot(
                me, node=name, parent_types=p_types,
                scene={"short_names": scene_names},
                world_matrix=tuple(c for row in obj.matrix_world for c in row),
                local_matrix=tuple(c for row in obj.matrix_basis for c in row),
                material_names=[s.material.name for s in obj.material_slots
                                if s.material],
                rotate_pivot=tuple(obj.matrix_world.translation),
                custom_normal_driven=bool(
                    getattr(me, "has_custom_normals", False)
                    or any(m.show_viewport and "smooth by angle" in m.name.lower()
                           for m in obj.modifiers)))
            owners[name] = mc_obj
        expect(len(snaps) >= 10,
               f"incremental parity saw only {len(snaps)} objects")
        census = runner.census_key(scene_names)

        full = {n: {f.rule: f.count for f in sck.run_checks(s, enabled=enabled)}
                for n, s in snaps.items()}
        cold, cold_stats = {}, {}
        for n, s in snaps.items():
            st = {}
            cold[n] = {f.rule: f.count for f in runner.run_object(
                s, enabled=enabled, census=census, stats=st)}
            cold_stats[n] = st
        runner.commit()
        warm, warm_stats = {}, {}
        for n, s in snaps.items():
            st = {}
            warm[n] = {f.rule: f.count for f in runner.run_object(
                s, enabled=enabled, census=census, stats=st)}
            warm_stats[n] = st
        runner.commit()

        mismatches = []
        for n in snaps:
            if cold[n] != full[n]:
                mismatches.append(f"{n}: cold != full")
            if warm[n] != full[n]:
                mismatches.append(f"{n}: warm != full")
            mc_obj = owners[n]
            for rule in sorted(enabled):
                chk = mc_obj._checks.get(CHECKER_KEY.get(rule, rule))
                addon_count = chk.count if chk is not None else 0
                if addon_count != warm[n].get(rule, 0):
                    mismatches.append(f"{n}.{rule}: addon {addon_count} "
                                      f"vs incremental {warm[n].get(rule, 0)}")
        expect(not mismatches,
               "incremental parity mismatches:\n    "
               + "\n    ".join(mismatches[:10]))
        for n, st in cold_stats.items():
            expect(st["hits"] + st["misses"] == len(enabled),
                   f"{n}: cold pass covered {st['hits'] + st['misses']} rules")
        for n, st in warm_stats.items():
            expect(st["hits"] == len(enabled) and st["misses"] == 0,
                   f"{n}: warm pass is not a total hit "
                   f"({st['hits']}/{st['misses']})")
        path = runner.path()
        expect(path and os.path.getsize(path) > 0,
               "cache file must exist after the run")
        return (f"{len(snaps)} objects, {len(enabled)} rules, warm 100% hits, "
                f"{os.path.getsize(path)} B on disk")
    finally:
        runner.reset()
        if prev_env is None:
            os.environ.pop(runner.ENV_DIR, None)
        else:
            os.environ[runner.ENV_DIR] = prev_env
        shutil.rmtree(tmp, ignore_errors=True)


def st_next_issue_edit_mode():
    ob = bpy.data.objects["ngon_cube_geo"]
    bpy.context.view_layer.objects.active = ob
    bpy.ops.object.mode_set("EXEC_DEFAULT", mode="EDIT")
    try:
        op = props_mod.ASSET_CHECKER_OT_next_issue
        expect(op.poll(bpy.context),
               "Next Issue poll failed from Edit Mode (poll regression)")
        res = bpy.ops.asset_checker.next_issue("EXEC_DEFAULT")
        expect(res == {"FINISHED"}, f"Next Issue returned {res}")
    finally:
        if bpy.context.mode != "OBJECT":
            bpy.ops.object.mode_set("EXEC_DEFAULT", mode="OBJECT")
    return "poll + cycle from Edit Mode OK"


def st_fix_wave():
    """Run the full fix set, re-validate, then run it again - a fix can
    surface a new finding (merge-by-distance leaves an isolated vert), the
    panel workflow repeats Fix until the object is clean."""
    all_cancelled = []
    for rnd in (1, 2):
        applied, cancelled = [], []
        for key, op_id in props_mod._FIX_OPERATORS.items():
            mod, ident = op_id.split(".")
            fn = getattr(getattr(bpy.ops, mod), ident)
            try:
                res = fn("EXEC_DEFAULT")
            except Exception as e:
                raise AssertionError(f"{op_id} raised: {e}")
            (applied if res == {"FINISHED"} else cancelled).append(key)
        all_cancelled = cancelled
        revalidate()
    return f"2 rounds done, round-2 idle ops: {len(all_cancelled)} ({all_cancelled})"


def st_defects_fixed():
    for name in ("ngons", "zero_area", "duplicate_verts", "isolated_verts",
                 "lamina", "zero_length_edges", "non_applied_transform",
                 "scale", "modifier_stack", "unused_data"):
        expect(max_count(name) == 0, f"{name} still flagged after fix: {counts(name)}")
    for name in ("mat_assignment", "missing_textures",
                 "uv_udim_bounds", "sharp_edges_not_hard"):
        expect(max_count(name) == 0, f"{name} false positive after fixes: {counts(name)}")
    return "all fixable defects resolved, clean probes still clean"


def st_reports():
    import json as _json
    op = props_mod.ASSET_CHECKER_OT_export_report
    report = op._build_report(bpy.context)
    expect(isinstance(report, dict) and report, "empty report dict")
    out = tempfile.gettempdir()
    op._write_json(report, p_json := os.path.join(out, "smoke_report.json"))
    op._write_csv(report, os.path.join(out, "smoke_report.csv"))
    op._write_html(report, os.path.join(out, "smoke_report.html"))
    with open(p_json, encoding="utf-8") as fh:
        parsed = _json.load(fh)
    expect(len(_json.dumps(parsed)) > 50, "JSON report suspiciously small")
    for p in (os.path.join(out, "smoke_report.csv"),
              os.path.join(out, "smoke_report.html")):
        expect(os.path.getsize(p) > 0, f"{p} empty")
    return "JSON/CSV/HTML written"


def st_dead_object_purge():
    probe = bmesh_obj("doomed_geo", lambda bm: cube_bm(bm, 0.3, (0, -50, 0)))
    add_mat(probe, "steel_doomed_mat")
    StukachCheck.objects[probe] = StukachCheckObject(probe)
    bpy.data.objects.remove(probe, do_unlink=True)
    StukachCheck._purge_dead_objects()
    alive = set()
    for o in list(StukachCheck.objects):
        try:
            alive.add(o.name)
        except ReferenceError:
            continue
    expect("doomed_geo" not in alive, "dead object survived purge")
    revalidate()  # full pass with the dead reference gone
    return "purged without exception"


def st_log_hygiene():
    log = os.path.join(tempfile.gettempdir(), "stukach.log")
    if not os.path.exists(log):
        # alog creates the file on first write - no file means nothing at all
        # was logged, which is exactly what a clean run should produce
        return "nothing logged at all"
    bad = []
    with open(log, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if ("Error in " in line or "error:" in line.lower()
                    or "Traceback" in line or "flush error" in line):
                bad.append(line.rstrip())
    expect(not bad, f"addon logged exceptions:\n    " + "\n    ".join(bad[:10]))
    return "no exceptions in stukach.log"


def main():
    print("=" * 60)
    print("[SMOKE] STUKACH headless smoke test")
    print("=" * 60)

    step("clean_scene", st_clean_scene)
    step("enable_checks", st_enable_checks)
    step("registry_sync", st_registry_sync)
    step("registry_dump", st_registry_dump)

    make_garden()
    step("validate_scene", st_validate)
    step("reuse_noop", st_reuse_noop)
    step("defects_flagged", st_defects_flagged)
    step("clean_probes", st_clean_probes)
    step("nan_uv_udim_map", st_nan_uv)
    step("z_fighting_inter", st_zfighting_inter)
    step("hierarchy_scan", st_hierarchy)
    step("core_parity", st_core_parity)
    step("incremental_parity", st_incremental_parity)
    step("next_issue_edit_mode", st_next_issue_edit_mode)
    step("fix_wave", st_fix_wave)
    step("defects_fixed", st_defects_fixed)
    step("reports", st_reports)
    step("dead_object_purge", st_dead_object_purge)
    step("log_hygiene", st_log_hygiene)

    failed = [r for r in RESULTS if not r[1]]
    print("=" * 60)
    for name, ok, info in RESULTS:
        if not ok:
            print(f"[SMOKE] FAILED STEP: {name}: {info}")
    verdict = "PASS" if not failed else "FAIL"
    print(f"SMOKE_RESULT: {verdict} ({len(RESULTS) - len(failed)}/{len(RESULTS)} steps)")
    print("=" * 60)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0 if not failed else 1)


main()

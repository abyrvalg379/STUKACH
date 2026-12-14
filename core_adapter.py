# -*- coding: utf-8 -*-
"""Blender adapter: Mesh (OBJECT mode) -> stukach_core.MeshSnapshot.

Stage-2 of the strangler: builds the DCC-free core snapshot from a bpy Mesh
with numpy foreach_get reads.  The pure-geometry rules (triangles, ngons,
zero_area, poles, boundary_edges, isolated_verts, zero_length_edges,
face_aspect_ratio, lamina, starlike, missing_uvs, duplicate_verts) are
computed by the core from this snapshot and are parity-proven against the
addon checks by the smoke core_parity step (19/19 gate).

lamina/starlike fields stay neutral placeholders: since stage-2 tranche 2
the core computes both from the contour geometry, the adapter flags are
informational only.
"""
import numpy


# Checks whose detection runs in the vendored core (updated per tranche).
# The CHECKS.md "Core" column is driven by this set via the smoke dump —
# name matches with core RULES are NOT delegation evidence.
CORE_DELEGATED = frozenset({
    "non_manifold", "lamina", "starlike", "duplicate_verts",
    "symmetry_x", "symmetry_y", "symmetry_z",
    "duplicated_names", "trailing_numbers", "parent_geometry",
    "uv_single_set", "uv_udim_bounds", "uv_micro_shell", "uv_overlap",
    "uv_stretch", "uv_texel_density", "uv_material_udim", "uv_padding",
    "origin_at_zero", "scale", "non_applied_transform",
    "mesh_data_naming", "mat_suffix", "mat_numbering",
    "uncentered_pivots", "sharp_edges",
})


def edge_conn_counts(n_verts, n_faces, n_edges, starts, totals, loop_verts,
                     edge_verts):
    """edge -> connected-face count from the corner walk (searchsorted lookup).

    Shared by the snapshot build and the fingerprint path so both produce the
    same counts: corner keys are face corners (a, b) of every loop, edge keys
    come from the edge table, and a stable argsort of the edge keys turns the
    lookup into one searchsorted per corner.

    *starts*/*totals*/*loop_verts*/*edge_verts* are int64 numpy arrays;
    returns an int64 array of length *n_edges*.
    """
    if not (len(loop_verts) and n_edges):
        return numpy.zeros(n_edges, dtype=numpy.int64)
    face_of_loop = numpy.repeat(numpy.arange(n_faces, dtype=numpy.int64), totals)
    pos = numpy.arange(len(loop_verts), dtype=numpy.int64) - numpy.repeat(starts, totals)
    nxt = starts[face_of_loop] + (pos + 1) % totals[face_of_loop]
    a = loop_verts
    b = loop_verts[nxt]
    corner = numpy.minimum(a, b) * n_verts + numpy.maximum(a, b)
    ev0 = edge_verts[0::2]
    ev1 = edge_verts[1::2]
    ekey = numpy.minimum(ev0, ev1) * n_verts + numpy.maximum(ev0, ev1)
    order = numpy.argsort(ekey, kind="stable")
    sk = ekey[order]
    hit_at = numpy.clip(numpy.searchsorted(sk, corner), 0, n_edges - 1)
    hit = sk[hit_at] == corner
    ids = order[hit_at][hit]
    return numpy.bincount(ids, minlength=n_edges)


def build_snapshot(me, node: str = "", shape: str = "",
                   parent_types=None, scene=None, world_matrix=None,
                   local_matrix=None, material_names=None,
                   rotate_pivot=None, custom_normal_driven=None):
    """Build a stukach_core MeshSnapshot from a bpy Mesh (OBJECT mode data)."""
    from . import _core

    uv_set_count = len(me.uv_layers)

    n_verts = len(me.vertices)
    co = numpy.empty(n_verts * 3, dtype=numpy.float64)
    me.vertices.foreach_get("co", co)
    points = [tuple(p) for p in co.reshape(-1, 3).tolist()]

    n_faces = len(me.polygons)
    n_loops = len(me.loops)
    starts = numpy.empty(n_faces, dtype=numpy.int64)
    totals = numpy.empty(n_faces, dtype=numpy.int64)
    me.polygons.foreach_get("loop_start", starts)
    me.polygons.foreach_get("loop_total", totals)
    loop_verts = numpy.empty(n_loops, dtype=numpy.int64)
    me.loops.foreach_get("vertex_index", loop_verts)
    lv = loop_verts.tolist()
    st = starts.tolist()
    tt = totals.tolist()
    face_verts = [tuple(lv[s:s + c]) for s, c in zip(st, tt)]

    area = numpy.empty(n_faces, dtype=numpy.float64)
    me.polygons.foreach_get("area", area)
    face_area = area.tolist()

    n_edges = len(me.edges)
    ev = numpy.empty(n_edges * 2, dtype=numpy.int64)
    me.edges.foreach_get("vertices", ev)
    edges = [tuple(e) for e in ev.reshape(-1, 2).tolist()]
    es = numpy.empty(n_edges, dtype=bool)
    me.edges.foreach_get("use_edge_sharp", es)
    edge_smooth = numpy.logical_not(es).tolist()   # the datablock stores sharp; smooth is its negation
    fs = numpy.empty(n_faces, dtype=bool)
    me.polygons.foreach_get("use_smooth", fs)
    face_smooth = fs.tolist()

    # connected-face counts from the same corner walk as the core's
    # MeshSnapshot.edge_faces — vectorized edge lookup (keys + searchsorted);
    # the walk itself lives in edge_conn_counts so the fingerprint path
    # hashes exactly these counts without building a snapshot
    edge_conn = edge_conn_counts(n_verts, n_faces, n_edges, starts, totals,
                                 loop_verts, ev).tolist()

    mat_idx = numpy.empty(n_faces, dtype=numpy.int64)
    me.polygons.foreach_get("material_index", mat_idx)
    face_mat = mat_idx.tolist()

    # first UV layer, flat per-face tuples; None when the mesh has no UV layer
    if me.uv_layers.active:
        uvs = numpy.empty(n_loops * 2, dtype=numpy.float64)
        me.uv_layers.active.data.foreach_get("uv", uvs)
        flat_uv = uvs.tolist()
        face_uvs = [tuple(flat_uv[s * 2:(s + c) * 2]) for s, c in zip(st, tt)]
    else:
        face_uvs = [None] * n_faces

    # neutral placeholders — lamina/starlike core rules must stay DISABLED on
    # this snapshot until the adapter computes real flags (stage-2 tranche 2)
    return _core.MeshSnapshot(
        node=node or (me.name if not shape else shape),
        shape=shape or node,
        short_name=node,
        shape_short=shape,
        points=points,
        face_verts=face_verts,
        face_area=face_area,
        face_lamina=[False] * n_faces,
        face_starlike=[True] * n_faces,
        face_uvs=face_uvs,
        edges=edges,
        edge_smooth=edge_smooth,
        edge_conn=edge_conn,
        face_smooth=face_smooth,
        parent_types=list(parent_types or []),
        scene=dict(scene or {}),
        uv_set_count=uv_set_count,
        world_matrix=tuple(world_matrix or ()),
        rotate_pivot=tuple(rotate_pivot or ()),
        local_matrix=tuple(local_matrix or ()),
        face_mat=face_mat,
        material_names=list(material_names or []),
        custom_normal_driven=custom_normal_driven,
    )


def build_snapshot_from_bm(bm, node: str = "", shape: str = "",
                           parent_types=None, scene=None, world_matrix=None,
                   local_matrix=None, material_names=None,
                   rotate_pivot=None, custom_normal_driven=None):
    """BMesh variant for EDIT mode (me.* is stale there).  Reads the same
    data the OBJECT-mode adapter does, straight off the live BMesh."""
    from . import _core

    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    points = [(v.co.x, v.co.y, v.co.z) for v in bm.verts]
    face_verts = [tuple(v.index for v in f.verts) for f in bm.faces]
    face_area = [f.calc_area() for f in bm.faces]
    edges = [(e.verts[0].index, e.verts[1].index) for e in bm.edges]
    edge_conn = [len(e.link_faces) for e in bm.edges]

    uvl = bm.loops.layers.uv.active
    if uvl is None and len(bm.loops.layers.uv):
        uvl = bm.loops.layers.uv[0]
    if uvl is not None:
        face_uvs = []
        for f in bm.faces:
            face_uvs.append(tuple(c for l in f.loops for c in (l[uvl].uv.x, l[uvl].uv.y)))
    else:
        face_uvs = [None] * len(bm.faces)

    return _core.MeshSnapshot(
        node=node or shape,
        shape=shape,
        short_name=node,
        shape_short=shape,
        points=points,
        face_verts=face_verts,
        face_area=face_area,
        face_lamina=[False] * len(bm.faces),
        face_starlike=[True] * len(bm.faces),
        face_uvs=face_uvs,
        edges=edges,
        edge_smooth=[e.smooth for e in bm.edges],
        edge_conn=edge_conn,
        face_smooth=[f.smooth for f in bm.faces],
        parent_types=list(parent_types or []),
        scene=dict(scene or {}),
        uv_set_count=len(bm.loops.layers.uv),
        world_matrix=tuple(world_matrix or ()),
        rotate_pivot=tuple(rotate_pivot or ()),
        local_matrix=tuple(local_matrix or ()),
        face_mat=[f.material_index for f in bm.faces],
        material_names=list(material_names or []),
        custom_normal_driven=custom_normal_driven,
    )

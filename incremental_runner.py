# -*- coding: utf-8 -*-
"""Adapter-side incremental cache for Blender.

The key contract and the SQLite container live in the vendored core
(``_core.incremental`` / ``_core.store``); this module owns only what is
Blender-specific: where the cache lives, when it is committed, and how to turn
caching off.

Location:
    * ``STUKACH_CACHE_DIR`` wins when set — a path, or "" / "0" to disable;
    * otherwise ``bpy.utils.user_resource('CACHE', path='stukach')``.

Caching is strictly optional: a missing directory or an unwritable file makes
every lookup miss and the RUN falls back to full evaluation.  Records are
content-addressed, so a moved/renamed scene cannot produce a wrong hit.
"""
import os

import numpy

from ._core import incremental as _inc
from ._core.model import MeshSnapshot
from ._core.store import CacheStore

ENV_DIR = "STUKACH_CACHE_DIR"

_store = None
_path = None
_RULE_STATS = {"hits": 0, "misses": 0}


def cache_dir():
    """Configured cache directory, or None when caching is disabled."""
    env = os.environ.get(ENV_DIR)
    if env is not None:
        return None if env.strip() in ("", "0") else env
    try:
        import bpy
    except Exception:
        return None
    # Blender 5.x only accepts DATAFILES/CONFIG/SCRIPTS/EXTENSIONS in
    # user_resource(); 'CACHE' raises ValueError there, so fall back to the
    # user datafiles directory instead of silently disabling the cache.
    for kind in ("CACHE", "DATAFILES"):
        try:
            path = bpy.utils.user_resource(kind, path="stukach")
        except Exception:
            continue
        if path:
            return path
    return None


def store():
    """The process-wide CacheStore, or None when caching is off/unavailable."""
    global _store, _path
    if _store is not None:
        return _store
    directory = cache_dir()
    if not directory:
        return None
    path = os.path.join(directory, "incremental.sqlite3")
    try:
        _store = CacheStore(path)
        _path = path
    except Exception:
        _store = None
    return _store


def path():
    """Path of the open store (None before the first :func:`store`)."""
    return _path


def commit():
    """Flush pending writes; safe to call at the end of a RUN."""
    if _store is not None:
        try:
            _store.commit()
        except Exception:
            pass


def reset():
    """Close and drop the singleton (scene switch, disabling, tests)."""
    global _store, _path
    if _store is not None:
        try:
            _store.close()
        except Exception:
            pass
    _store = None
    _path = None


def census_key(short_names):
    """Scene short-name census digest for ``duplicated_names``."""
    return _inc.census_key(short_names)


def scene_census(scene_objects):
    """Census of the scene an update cycle was taken from."""
    names = {}
    for o in scene_objects:
        names[o.name] = names.get(o.name, 0) + 1
    return _inc.census_key(names)


def mesh_field_arrays(me, custom_normal_driven=None):
    """Raw field arrays of the ``geom`` and ``uv`` groups for a bpy Mesh.

    Same values, order and dtypes the ``core_adapter`` snapshot carries, so a
    digest over these arrays equals the digest of the snapshot's group and a
    cache hit no longer needs the snapshot itself.  Ragged corners arrive as
    ``(counts, flat)``, UV data as ``(present, values)`` — the shapes
    :func:`stukach_core.incremental.group_key_arrays` expects."""
    from .core_adapter import edge_conn_counts

    n_verts = len(me.vertices)
    n_faces = len(me.polygons)
    n_loops = len(me.loops)
    n_edges = len(me.edges)

    co = numpy.empty(n_verts * 3, dtype=numpy.float64)
    me.vertices.foreach_get("co", co)
    points = co.reshape(-1, 3)

    starts = numpy.empty(n_faces, dtype=numpy.int64)
    totals = numpy.empty(n_faces, dtype=numpy.int64)
    me.polygons.foreach_get("loop_start", starts)
    me.polygons.foreach_get("loop_total", totals)
    loop_verts = numpy.empty(n_loops, dtype=numpy.int64)
    me.loops.foreach_get("vertex_index", loop_verts)
    face_verts = (totals, loop_verts)

    area = numpy.empty(n_faces, dtype=numpy.float64)
    me.polygons.foreach_get("area", area)

    ev = numpy.empty(n_edges * 2, dtype=numpy.int64)
    me.edges.foreach_get("vertices", ev)
    sharp = numpy.empty(n_edges, dtype=bool)
    me.edges.foreach_get("use_edge_sharp", sharp)
    face_smooth = numpy.empty(n_faces, dtype=bool)
    me.polygons.foreach_get("use_smooth", face_smooth)

    conn = edge_conn_counts(n_verts, n_faces, n_edges, starts, totals,
                            loop_verts, ev)

    mat_idx = numpy.empty(n_faces, dtype=numpy.int64)
    me.polygons.foreach_get("material_index", mat_idx)

    # the adapter reads the active layer once; a face is UV-less only when the
    # mesh has no layer at all (per-face gaps are not representable otherwise)
    uv_set_count = len(me.uv_layers)
    uv_layer = me.uv_layers.active
    if uv_layer is not None:
        uvs = numpy.empty(n_loops * 2, dtype=numpy.float64)
        uv_layer.data.foreach_get("uv", uvs)
        present = numpy.ones(n_faces, dtype=bool)
    else:
        uvs = numpy.zeros(0, dtype=numpy.float64)
        present = numpy.zeros(n_faces, dtype=bool)

    return {
        "geom": {
            "points": points,
            "face_verts": face_verts,
            "edges": ev.reshape(-1, 2),
            "edge_conn": conn,
            "face_area": area,
            "edge_smooth": numpy.logical_not(sharp),  # stores sharp, smooth is its negation
            "face_smooth": face_smooth,
            "custom_normal_driven": custom_normal_driven,
            # not hashed (GROUPS drives that): the ragged → tuple rebuild a
            # lazily materialised snapshot needs
            "starts": starts,
        },
        "uv": {
            "face_uvs": (present, uvs),
            "uv_set_count": uv_set_count,
            "face_verts": face_verts,
            "points": points,           # uv only counts the vertices
            "face_mat": mat_idx,
            "starts": starts,
        },
    }


# ── arrays-first snapshot ───────────────────────────────────────────────────
# The heavy snapshot fields are Python lists of tuples built from the same
# arrays.  A cache hit never reads them, so a warm RUN should not pay for
# them: LazyMeshSnapshot builds each list on first access, exactly as
# core_adapter.build_snapshot would have.

def _b_points(a):
    return [tuple(row) for row in a["points"].tolist()]


def _b_face_verts(a):
    counts = a["face_verts"][0].tolist()
    flat = a["face_verts"][1].tolist()
    return [tuple(flat[s:s + c]) for s, c in zip(a["starts"].tolist(), counts)]


def _b_face_area(a):
    return a["face_area"].tolist()


def _b_edges(a):
    return [tuple(e) for e in a["edges"].tolist()]


def _b_edge_smooth(a):
    return a["edge_smooth"].tolist()


def _b_face_smooth(a):
    return a["face_smooth"].tolist()


def _b_edge_conn(a):
    return a["edge_conn"].tolist()


def _b_face_mat(a):
    return a["face_mat"].tolist()


def _b_face_uvs(a):
    present = a["face_uvs"][0]
    if not len(present) or not present.all():
        return [None] * len(a["face_verts"][0])
    vals = a["face_uvs"][1].tolist()
    counts = a["face_verts"][0].tolist()
    return [tuple(vals[s * 2:(s + c) * 2])
            for s, c in zip(a["starts"].tolist(), counts)]


_LAZY_FIELDS = {
    "points": ("geom", _b_points),
    "face_verts": ("geom", _b_face_verts),
    "face_area": ("geom", _b_face_area),
    "edges": ("geom", _b_edges),
    "edge_smooth": ("geom", _b_edge_smooth),
    "face_smooth": ("geom", _b_face_smooth),
    "edge_conn": ("geom", _b_edge_conn),
    "face_uvs": ("uv", _b_face_uvs),
    "face_mat": ("uv", _b_face_mat),
}


class LazyMeshSnapshot(MeshSnapshot):
    """MeshSnapshot whose heavy fields materialise on first read.

    ``field_arrays`` carries the raw arrays, so the core hashes a group
    straight from them and ``cached_rule`` never forces the lists.  Reading a
    field builds it once, with the adapter's exact values: a miss costs what
    the eager adapter costs, a hit costs nothing."""

    def __init__(self, arrays, **fields):
        self._arrays = arrays
        self._built = {}
        for name, value in fields.items():
            setattr(self, name, value)

    def __repr__(self):
        return "LazyMeshSnapshot(%r, materialised=%d)" % (
            self.node, len(self._built))


def _lazy_prop(name):
    group, builder = _LAZY_FIELDS[name]

    def _get(self):
        value = self._built.get(name)
        if value is None:
            value = builder(self._arrays[group])
            self._built[name] = value
        return value

    def _set(self, value):
        self._built[name] = value
    return property(_get, _set)


for _name in _LAZY_FIELDS:
    setattr(LazyMeshSnapshot, _name, _lazy_prop(_name))


def lazy_snapshot(me, custom_normal_driven=None, **fields):
    """Arrays-first snapshot of an OBJECT-mode mesh (no list building yet)."""
    arrays = mesh_field_arrays(me, custom_normal_driven)
    n_faces = len(me.polygons)
    fields.setdefault("uv_set_count", arrays["uv"]["uv_set_count"])
    fields.setdefault("custom_normal_driven", custom_normal_driven)
    fields.setdefault("face_lamina", [False] * n_faces)
    fields.setdefault("face_starlike", [True] * n_faces)
    fields["field_arrays"] = arrays
    return LazyMeshSnapshot(arrays, **fields)


def run_object(snap, enabled=None, params=None, *, census=None, stats=None):
    """Object-scope rules through the cache.  With caching disabled this is a
    plain full evaluation — the caller never needs a second code path."""
    return _inc.run_checks_incremental(snap, enabled, params, store(),
                                       census=census, stats=stats)


def _snap_memo(snap):
    """Per-snapshot key memo.  A snapshot is rebuilt every update cycle, so
    the memo dies with the cycle — exactly the lifetime a key has."""
    memo = getattr(snap, "_inc_memo", None)
    if memo is None:
        memo = {"groups": {}, "keys": {}}
        try:
            snap._inc_memo = memo
        except Exception:
            return {"groups": {}, "keys": {}}
    return memo


def _group_keys(snap, ruleset, groups):
    memo = _snap_memo(snap)["groups"]
    out = {}
    for g in groups:
        mk = (ruleset, g)
        key = memo.get(mk)
        if key is None:
            key = _inc.group_key(snap, g, ruleset)
            memo[mk] = key
        out[g] = key
    return out


def cached_rule(rule_id, snap, **params):
    """One core rule through the store; the Finding is identical either way.

    The ruleset digest carries this rule id and its params, so changing a
    threshold misses the record instead of reusing the old verdict.  Clean
    results are cached too (a clean rule would otherwise miss forever).

    Keys are memoised on the snapshot: the sharing rules (geom is read by a
    dozen of them) hash their group once per cycle, not once per call."""
    st = store()
    if st is None or rule_id not in _inc.RULE_GROUPS:
        return _inc.RULES[rule_id][1](snap, **params)
    pkey = (rule_id, _inc._jsonable(params))
    keys_memo = _snap_memo(snap)["keys"]
    key = keys_memo.get(pkey)
    if key is None:
        ruleset = _inc.ruleset_id(enabled=[rule_id], params={rule_id: params})
        groups = _group_keys(snap, ruleset, _inc.RULE_GROUPS[rule_id])
        census = None
        if rule_id in _inc.CENSUS_RULES:
            census = _inc.census_key((snap.scene or {}).get("short_names"))
        key = _inc.record_key(groups, rule_id, census)
        keys_memo[pkey] = key
    blob = st.get(key)
    if blob is None:
        finding = _inc.RULES[rule_id][1](snap, **params)
        st.put(key, _inc.encode_finding(finding))
        _RULE_STATS["misses"] += 1
    else:
        finding = _inc.decode_finding(blob)
        _RULE_STATS["hits"] += 1
    return finding
    blob = st.get(key)
    if blob is None:
        finding = _inc.RULES[rule_id][1](snap, **params)
        st.put(key, _inc.encode_finding(finding))
        _RULE_STATS["misses"] += 1
    else:
        finding = _inc.decode_finding(blob)
        _RULE_STATS["hits"] += 1
    return finding


def rule_stats():
    """Per-process hit/miss counters of :func:`cached_rule`."""
    return dict(_RULE_STATS)


def scene_inputs(snaps, rule_id, compute, guards=(), prime=None):
    """{owner: input} for one scene rule, served from the cache when possible.

    *compute(snap)* must return exactly what the rule's own extractor returns
    (``_island_uv_points`` for uv_padding, ``_face_world_data`` for
    z_fighting_inter), so a cache hit is indistinguishable from extraction.
    The verdict itself is never cached: the caller always runs the batch over
    the current object set.

    *prime(owner, snap, value)* runs on a store hit so the snapshot's own memo
    can be filled: reading the memo is cheaper than decoding the store, and a
    session usually runs several passes over the same snapshots."""
    st = store()
    if st is None:
        return {owner: compute(snap) for owner, snap in snaps.items()}
    ruleset = _inc.scene_ruleset()
    out = {}
    for owner, snap in snaps.items():
        key = _inc.scene_input_key(snap, rule_id, ruleset, guards)
        blob = st.get(key)
        if blob is None:
            value = compute(snap)
            st.put(key, _inc.encode_scene_input(rule_id, value))
        else:
            value = _inc.decode_scene_input(rule_id, blob)
            if prime is not None:
                try:
                    prime(owner, snap, value)
                except Exception:
                    pass
        out[owner] = value
    commit()
    return out

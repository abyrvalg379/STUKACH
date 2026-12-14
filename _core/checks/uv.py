# -*- coding: utf-8 -*-
"""UV evaluators: uv-set count, UV islands, UDIM bounds, micro shells.

Island welding is Blender-parity: two faces share an island when they have
the same 3-D edge AND identical UV positions (rounded to 6 decimals) on that
edge's corners.  Faces the adapter reports without UVs (None) are excluded
from islands entirely — missing_uvs owns that verdict."""
from __future__ import annotations

from typing import List, Optional

from ..model import MeshSnapshot, Finding


def _uv_islands_numpy(snap: MeshSnapshot, precision: int = 6):
    """Vectorized island labelling: rounded-UV edge keys + min-label
    propagation, no per-corner Python loops (the reference dict/union-find
    path stays as a fallback)."""
    import numpy as np
    face_uvs = snap.face_uvs
    n = len(face_uvs)
    if n == 0 or all(uvs is None for uvs in face_uvs):
        return None
    fv = snap.face_verts
    if not fv:
        return None
    npts = max(1, len(snap.points))
    n_common = min(n, len(fv))
    arity = np.fromiter((len(v) for v in fv[:n_common]),
                        dtype=np.int64, count=n_common)
    has = np.fromiter((uvs is not None for uvs in face_uvs[:n_common]),
                      dtype=bool, count=n_common)

    faces_parts, keys_parts = [], []
    for na in np.unique(arity[has]):
        ids = np.nonzero((arity == na) & has)[0]
        if not ids.size:
            continue
        idx = np.fromiter((v for fi in ids for v in fv[fi]),
                          dtype=np.int64, count=ids.size * na).reshape(ids.size, na)
        flat = np.fromiter((x for fi in ids for x in face_uvs[fi]),
                           dtype=np.float64, count=ids.size * 2 * na)
        uv = flat.reshape(ids.size, na, 2)
        r = np.round(uv, precision)
        r = np.where(r == 0.0, 0.0, r)
        bits = r.view(np.int64)
        ub = bits[..., 0]
        vb = bits[..., 1]
        nxt = np.roll(idx, -1, axis=1)
        swap = idx >= nxt
        un = np.roll(ub, -1, axis=1)
        vn = np.roll(vb, -1, axis=1)
        ka_u = np.where(swap, un, ub)
        ka_v = np.where(swap, vn, vb)
        kb_u = np.where(swap, ub, un)
        kb_v = np.where(swap, vb, vn)
        ek = np.minimum(idx, nxt) * npts + np.maximum(idx, nxt)
        faces_parts.append(np.repeat(ids, na))
        keys_parts.append(np.stack([ek.ravel(), ka_u.ravel(), ka_v.ravel(),
                                    kb_u.ravel(), kb_v.ravel()], axis=1))

    if not faces_parts:
        return None
    faces = np.concatenate(faces_parts)
    keys = np.concatenate(keys_parts, axis=0)

    _uniq, inv, cnt = np.unique(keys, axis=0, return_inverse=True,
                                return_counts=True)
    inv = np.asarray(inv).ravel()
    multi = cnt[inv] > 1
    if multi.any():
        g = inv[multi]
        f = faces[multi]
        order = np.argsort(g, kind="stable")
        g = g[order]
        f = f[order]
        uniq_g, first = np.unique(g, return_index=True)
        grp_first = np.repeat(f[first], cnt[uniq_g])
        u, v = f, grp_first
        keep = u != v
        u, v = u[keep], v[keep]
        parent = np.arange(n)
        for _ in range(1024):
            pu = parent[u]
            pv = parent[v]
            m = np.minimum(pu, pv)
            if np.array_equal(pu, m) and np.array_equal(pv, m):
                break
            np.minimum.at(parent, u, m)
            np.minimum.at(parent, v, m)
            parent = parent[parent]
        labels = parent
    else:
        labels = np.arange(n)

    out = np.full(n, -1, dtype=np.int64)
    uv_faces = np.zeros(n, dtype=bool)
    uv_faces[:n_common] = has
    lab = labels[uv_faces]
    if lab.size:
        _uniq_lab, comp = np.unique(lab, return_inverse=True)
        out[uv_faces] = np.asarray(comp).ravel()
    return out.tolist()


def uv_islands(snap: MeshSnapshot, precision: int = 6) -> Optional[List[int]]:
    """UV-island id per face (union-find), or None without an active UV set.

    Loop order follows the face contour: corner i's UV neighbours are
    corners (i-1, i+1) of the same face, so loop indices are derived from
    the per-face flat uv tuples.  numpy label propagation with the reference
    implementation as a fallback."""
    if precision == 6:
        cached = getattr(snap, "_uv_islands", None)
        if cached is not None:
            return cached
    try:
        out = _uv_islands_numpy(snap, precision)
    except Exception:
        out = _uv_islands_ref(snap, precision)
    if precision == 6:
        snap._uv_islands = out
    return out


def _uv_islands_ref(snap: MeshSnapshot, precision: int = 6) -> Optional[List[int]]:
    """UV-island id per face (union-find), or None without an active UV set.

    Loop order follows the face contour: corner i's UV neighbours are
    corners (i-1, i+1) of the same face, so loop indices are derived from
    the per-face flat uv tuples."""
    if precision == 6:
        cached = getattr(snap, '_uv_islands', None)
        if cached is not None:
            return cached
    face_uvs = snap.face_uvs
    if not face_uvs or all(uvs is None for uvs in face_uvs):
        return None

    lu: List[Optional[tuple]] = []
    for pi, uvs in enumerate(face_uvs):
        nv = len(snap.face_verts[pi]) if pi < len(snap.face_verts) else 0
        if uvs is None:
            # keep the loop-index alignment: one entry per corner
            lu.extend([None] * nv)
            continue
        for i in range(0, len(uvs), 2):
            lu.append((round(uvs[i], precision), round(uvs[i + 1], precision)))

    n = len(face_uvs)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edge_map = {}
    loop_base = 0
    for pi, verts in enumerate(snap.face_verts):
        uvs = face_uvs[pi]
        if uvs is None:
            continue
        nv = len(verts)
        for i in range(nv):
            li0 = loop_base + i
            li1 = loop_base + (i + 1) % nv
            v0, v1 = verts[i], verts[(i + 1) % nv]
            u0, u1 = lu[li0], lu[li1]
            if v0 < v1:
                edge_map.setdefault((v0, v1), []).append((pi, u0, u1))
            else:
                edge_map.setdefault((v1, v0), []).append((pi, u1, u0))
        loop_base += nv

    for entries in edge_map.values():
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                pa, ua0, ua1 = entries[i]
                pb, ub0, ub1 = entries[j]
                if ua0 == ub0 and ua1 == ub1:
                    ra, rb = find(pa), find(pb)
                    if ra != rb:
                        parent[ra] = rb

    roots = {}
    out = [-1] * n
    for pi in range(n):
        if face_uvs[pi] is None:
            continue
        r = find(pi)
        if r not in roots:
            roots[r] = len(roots)
        out[pi] = roots[r]
    if precision == 6:
        snap._uv_islands = out
    return out


def check_uv_single_set(snap: MeshSnapshot, expected: int = 1) -> Optional[Finding]:
    """Exactly one UV set on the mesh (extra sets double the texture work;
    none at all is missing_uvs' territory — this rule just counts sets)."""
    n = snap.uv_set_count
    if n is None or n == expected:
        return None
    return Finding("uv_single_set", "WARNING", 1,
                   metric="%d UV set(s)" % n if n else "no UV set")


def _island_uv_bbox(snap: MeshSnapshot, p2i: List[int],
                    n_islands: int):
    """Per-island UV bbox: (u_min, v_min, u_max, v_max) lists.

    Non-finite UV values (NaN leftovers) are skipped — they cannot legally
    participate in tile math, and missing_uvs owns garbage-UV verdicts."""
    from math import isfinite
    INF = float("inf")
    u_min = [INF] * n_islands
    v_min = [INF] * n_islands
    u_max = [-INF] * n_islands
    v_max = [-INF] * n_islands
    for fi, uvs in enumerate(snap.face_uvs):
        isl = p2i[fi]
        if isl < 0 or uvs is None:
            continue
        for i in range(0, len(uvs), 2):
            u, v = uvs[i], uvs[i + 1]
            if not (isfinite(u) and isfinite(v)):
                continue
            if u < u_min[isl]: u_min[isl] = u
            if u > u_max[isl]: u_max[isl] = u
            if v < v_min[isl]: v_min[isl] = v
            if v > v_max[isl]: v_max[isl] = v
    return u_min, v_min, u_max, v_max


def check_uv_udim_bounds(snap: MeshSnapshot, eps: float = 1e-5) -> Optional[Finding]:
    """UV islands whose bbox spans more than one 1x1 UDIM tile — such shells
    land on several tiles and break single-tile texture assignments."""
    import math
    from math import isfinite
    p2i = uv_islands(snap)
    if p2i is None:
        return None
    n_islands = max(p2i) + 1
    u_min, v_min, u_max, v_max = _island_uv_bbox(snap, p2i, n_islands)
    bad_faces: List[tuple] = []
    bad_count = 0
    for isl in range(n_islands):
        if not (isfinite(u_min[isl]) and isfinite(v_min[isl])
                and isfinite(u_max[isl]) and isfinite(v_max[isl])):
            continue   # island with no finite UVs — nothing to measure
        if (math.floor(u_max[isl] - eps) > math.floor(u_min[isl] + eps)
                or math.floor(v_max[isl] - eps) > math.floor(v_min[isl] + eps)):
            bad_count += 1
            bad_faces.extend(("face", fi) for fi, i in enumerate(p2i) if i == isl)
    if not bad_count:
        return None
    return Finding("uv_udim_bounds", "BLOCKER", bad_count, bad_faces)


def check_uv_micro_shell(snap: MeshSnapshot,
                         island_area: float = 1e-5) -> Optional[Finding]:
    """UV islands whose total UV area is below *island_area* — collapsed or
    forgotten shells too small to receive meaningful texture detail
    (≈ 6px x 6px at 2048 for the default threshold).  Area sums the fan
    triangles of each face's UV contour."""
    p2i = uv_islands(snap)
    if p2i is None:
        return None
    n_islands = max(p2i) + 1
    areas = [0.0] * n_islands
    for fi, uvs in enumerate(snap.face_uvs):
        isl = p2i[fi]
        if isl < 0 or uvs is None:
            continue
        nv = len(uvs) // 2
        if nv < 3:
            continue
        ax, ay = uvs[0], uvs[1]
        for i in range(1, nv - 1):
            bx, by = uvs[i * 2], uvs[i * 2 + 1]
            cx, cy = uvs[(i + 1) * 2], uvs[(i + 1) * 2 + 1]
            areas[isl] += abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) * 0.5
    bad = [isl for isl in range(n_islands) if areas[isl] < island_area]
    if not bad:
        return None
    bad_set = set(bad)
    bad_faces = [("face", fi) for fi, i in enumerate(p2i) if i in bad_set]
    return Finding("uv_micro_shell", "WARNING", len(bad), bad_faces)


# ── UV overlap (inter-island) ────────────────────────────────────────────────
# Exact 2-D tests ported 1:1 from the addon implementation (strangler 4b) —
# strict epsilons are semantic: on-edge touches are NOT overlaps.


def _uv_point_in_tri_strict(p, a, b, c) -> bool:
    """Point P strictly inside triangle ABC (2D); on-edge returns False."""
    def cross(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])
    d1, d2, d3 = cross(a, b, p), cross(b, c, p), cross(c, a, p)
    eps = 1e-9
    return (d1 > eps and d2 > eps and d3 > eps) or (d1 < -eps and d2 < -eps and d3 < -eps)


def _seg_intersect_2d(p1, p2, p3, p4) -> bool:
    """True if segment p1-p2 strictly intersects segment p3-p4 (not at shared endpoints)."""
    def cross2d(a, b):
        return a[0] * b[1] - a[1] * b[0]
    rx = p2[0] - p1[0]
    ry = p2[1] - p1[1]
    sx = p4[0] - p3[0]
    sy = p4[1] - p3[1]
    rxs = cross2d((rx, ry), (sx, sy))
    if abs(rxs) < 1e-10:
        return False  # parallel or collinear
    qpx = p3[0] - p1[0]
    qpy = p3[1] - p1[1]
    t = cross2d((qpx, qpy), (sx, sy)) / rxs
    u = cross2d((qpx, qpy), (rx, ry)) / rxs
    eps = 1e-9
    return eps < t < 1.0 - eps and eps < u < 1.0 - eps


def _uv_tris_truly_overlap(t1, t2) -> bool:
    """True if two UV triangles genuinely overlap (not just share an edge).

    1. Any vertex of t1 strictly inside t2 (and vice versa).
    2. Exact-duplicate / stacked triangles — centroid test.
    3. X-crossing: edges cross without any vertex containment."""
    a1, b1, c1 = t1
    a2, b2, c2 = t2
    for p in (a1, b1, c1):
        if _uv_point_in_tri_strict(p, a2, b2, c2):
            return True
    for p in (a2, b2, c2):
        if _uv_point_in_tri_strict(p, a1, b1, c1):
            return True
    mid1 = ((a1[0] + b1[0] + c1[0]) / 3, (a1[1] + b1[1] + c1[1]) / 3)
    if _uv_point_in_tri_strict(mid1, a2, b2, c2):
        return True
    mid2 = ((a2[0] + b2[0] + c2[0]) / 3, (a2[1] + b2[1] + c2[1]) / 3)
    if _uv_point_in_tri_strict(mid2, a1, b1, c1):
        return True
    edges1 = ((a1, b1), (b1, c1), (c1, a1))
    edges2 = ((a2, b2), (b2, c2), (c2, a2))
    for e1 in edges1:
        for e2 in edges2:
            if _seg_intersect_2d(e1[0], e1[1], e2[0], e2[1]):
                return True
    return False


def _uv_grid_pairs(aabbs, tri_poly, tri_island, grid_size: int = 128):
    """Vectorized 2D spatial-hash broad phase.

    Same contract as _uv_grid_candidates: (i, j) with i < j, different
    polygons and — when islands are given — different islands.  Returns None
    when the candidate volume is pathological (caller falls back)."""
    import numpy as np
    a = np.asarray(aabbs, dtype=np.float64)
    n = int(a.shape[0])
    if n == 0:
        return []
    u_lo = float(a[:, 0].min())
    v_lo = float(a[:, 1].min())
    u_hi = float(a[:, 2].max())
    v_hi = float(a[:, 3].max())
    span_u = u_hi - u_lo
    span_v = v_hi - v_lo
    poly = np.asarray(tri_poly)
    isl = np.asarray(tri_island) if len(tri_island) else None
    if span_u < 1e-12 or span_v < 1e-12:
        ii, jj = np.triu_indices(n, 1)
        keep = poly[ii] != poly[jj]
        if isl is not None:
            keep &= isl[ii] != isl[jj]
        return list(zip(ii[keep].tolist(), jj[keep].tolist()))
    inv_u = (grid_size - 1) / span_u
    inv_v = (grid_size - 1) / span_v
    gx0 = np.floor((a[:, 0] - u_lo) * inv_u).astype(np.int64)
    gx1 = np.floor((a[:, 2] - u_lo) * inv_u).astype(np.int64)
    gy0 = np.floor((a[:, 1] - v_lo) * inv_v).astype(np.int64)
    gy1 = np.floor((a[:, 3] - v_lo) * inv_v).astype(np.int64)
    nx = gx1 - gx0 + 1
    ny = gy1 - gy0 + 1
    cnt = nx * ny
    tot = int(cnt.sum())
    if tot <= 0:
        return []
    if tot > 20_000_000:
        return None
    tri = np.repeat(np.arange(n, dtype=np.int64), cnt)
    starts = np.cumsum(cnt) - cnt
    offs = np.arange(tot, dtype=np.int64) - np.repeat(starts, cnt)
    ny_e = np.repeat(ny, cnt)
    dy = offs % ny_e
    dx = offs // ny_e
    gx = np.repeat(gx0, cnt) + dx
    gy = np.repeat(gy0, cnt) + dy
    cell = gx * int(grid_size) + gy
    order = np.argsort(cell, kind="stable")
    tri = tri[order]
    cell = cell[order]
    _uniq, starts_c, counts_c = np.unique(cell, return_index=True,
                                          return_counts=True)
    local = np.arange(tri.size, dtype=np.int64) - np.repeat(starts_c, counts_c)
    remaining = np.repeat(counts_c, counts_c) - local - 1
    total = int(remaining.sum())
    if total <= 0:
        return []
    if total > 20_000_000:
        return None
    src = np.repeat(np.arange(tri.size, dtype=np.int64), remaining)
    st = np.cumsum(remaining) - remaining
    k = np.arange(total, dtype=np.int64) - np.repeat(st, remaining)
    dst = src + 1 + k
    i = tri[src]
    j = tri[dst]
    lo = np.minimum(i, j)
    hi = np.maximum(i, j)
    pair = np.unique(lo * n + hi)
    lo = pair // n
    hi = pair % n
    keep = poly[lo] != poly[hi]
    if isl is not None:
        keep &= isl[lo] != isl[hi]
    return list(zip(lo[keep].tolist(), hi[keep].tolist()))


def _uv_grid_candidates(aabbs, tri_poly, tri_island, grid_size: int = 128):
    """2D spatial-hash broad-phase over pre-computed AABB lists.

    Returns (i, j) pairs with i < j, different polygons, and — when island
    ids are given — different UV islands (intra-island self-overlaps of
    manually folded shells are the addon's documented blind spot)."""
    n = len(aabbs)
    if n == 0:
        return []
    u_lo = min(a[0] for a in aabbs)
    v_lo = min(a[1] for a in aabbs)
    u_hi = max(a[2] for a in aabbs)
    v_hi = max(a[3] for a in aabbs)
    span_u = u_hi - u_lo
    span_v = v_hi - v_lo
    if span_u < 1e-12 or span_v < 1e-12:
        return [(i, j) for i in range(n) for j in range(i + 1, n)
                if tri_poly[i] != tri_poly[j]
                and (not tri_island or tri_island[i] != tri_island[j])]
    inv_u = (grid_size - 1) / span_u
    inv_v = (grid_size - 1) / span_v
    grid = {}
    for i in range(n):
        umin, vmin, umax, vmax = aabbs[i]
        for gx in range(int((umin - u_lo) * inv_u), int((umax - u_lo) * inv_u) + 1):
            for gy in range(int((vmin - v_lo) * inv_v), int((vmax - v_lo) * inv_v) + 1):
                grid.setdefault(gx * grid_size + gy, []).append(i)
    seen = set()
    out = []
    for cell in grid.values():
        m = len(cell)
        for a in range(m):
            i = cell[a]
            for b in range(a + 1, m):
                j = cell[b]
                key = (i, j) if i < j else (j, i)
                if key in seen:
                    continue
                seen.add(key)
                if tri_poly[key[0]] == tri_poly[key[1]]:
                    continue
                if tri_island and tri_island[key[0]] == tri_island[key[1]]:
                    continue
                out.append(key)
    return out


def check_uv_overlap(snap: MeshSnapshot, max_tris: int = 80_000,
                     grid_size: int = 128) -> Optional[Finding]:
    """Overlapping UV triangles from DIFFERENT islands (inter-island overlaps
    — the common pipeline problem; manually folded intra-island shells are
    the documented blind spot).

    Fan-triangulates each face's UV contour, drops non-finite triangles
    before any grid math, broad-phases on a 2D grid, then exact-tests the
    survivors.  count = flagged polygons."""
    from math import isfinite
    p2i = uv_islands(snap)
    if p2i is None:
        return None

    tris = []          # (face_idx, (u,v), (u,v), (u,v))
    for fi, uvs in enumerate(snap.face_uvs):
        if uvs is None:
            continue
        nv = len(uvs) // 2
        for i in range(1, nv - 1):
            tris.append((fi,
                         (uvs[0], uvs[1]),
                         (uvs[i * 2], uvs[i * 2 + 1]),
                         (uvs[(i + 1) * 2], uvs[(i + 1) * 2 + 1])))
    n_tris = len(tris)
    if n_tris == 0 or n_tris > max_tris:
        return None

    tris = [t for t in tris
            if all(isfinite(c) for c in t[1] + t[2] + t[3])]
    if not tris:
        return None

    aabbs = []
    tri_poly = []
    tri_isl = []
    for fi, a, b, c in tris:
        us = (a[0], b[0], c[0])
        vs = (a[1], b[1], c[1])
        aabbs.append((min(us), min(vs), max(us), max(vs)))
        tri_poly.append(fi)
        tri_isl.append(p2i[fi])

    flagged_polys = set()
    pairs = _uv_grid_pairs(aabbs, tri_poly, tri_isl, grid_size)
    if pairs is None:
        pairs = _uv_grid_candidates(aabbs, tri_poly, tri_isl, grid_size)
    for i, j in pairs:
        umin_i, vmin_i, umax_i, vmax_i = aabbs[i]
        umin_j, vmin_j, umax_j, vmax_j = aabbs[j]
        if (umax_i < umin_j or umax_j < umin_i
                or vmax_i < vmin_j or vmax_j < vmin_i):
            continue
        if _uv_tris_truly_overlap(tris[i][1:], tris[j][1:]):
            flagged_polys.add(tris[i][0])
            flagged_polys.add(tris[j][0])
    if not flagged_polys:
        return None
    return Finding("uv_overlap", "BLOCKER", len(flagged_polys),
                   [("face", fi) for fi in sorted(flagged_polys)])


# ── UV stretch + texel density ───────────────────────────────────────────────

def check_uv_stretch(snap: MeshSnapshot, threshold: float = 0.5) -> Optional[Finding]:
    """Faces whose UV corner angles deviate from the 3-D corner angles by
    more than *threshold* radians — any stretched corner flags the face.

    3-D angles are measured in LOCAL space (the addon compares me.vertices
    coords, not world positions); degenerate corners (zero-length edges in
    3-D or UV) are skipped, not flagged.  Vectorized per arity group."""
    import numpy as np
    nf = len(snap.face_verts)
    if not nf:
        return None
    P = np.asarray(snap.points, dtype=np.float64)
    if P.size == 0:
        return None
    face_uvs = snap.face_uvs
    n_common = min(nf, len(face_uvs))
    arity = np.fromiter((len(v) for v in snap.face_verts[:n_common]),
                        dtype=np.int64, count=n_common)
    has = np.fromiter((uvs is not None for uvs in face_uvs[:n_common]),
                      dtype=bool, count=n_common)

    bad = []
    for n in np.unique(arity[has]):
        if n < 1:
            continue
        ids = np.nonzero((arity == n) & has)[0]
        if not ids.size:
            continue
        idx = np.fromiter((v for fi in ids for v in snap.face_verts[fi]),
                          dtype=np.int64, count=ids.size * n).reshape(ids.size, n)
        flat = np.fromiter((x for fi in ids for x in face_uvs[fi]),
                           dtype=np.float64, count=ids.size * 2 * n)
        uv = flat.reshape(ids.size, n, 2)
        poly = P[idx]
        nxt = np.roll(poly, -1, axis=1)
        prv = np.roll(poly, 1, axis=1)
        e0 = nxt - poly
        e1 = prv - poly
        m0 = np.sqrt((e0 ** 2).sum(axis=2))
        m1 = np.sqrt((e1 ** 2).sum(axis=2))
        uvn = np.roll(uv, -1, axis=1)
        uvp = np.roll(uv, 1, axis=1)
        au = uvn - uv
        av = uvp - uv
        ma = np.sqrt((au ** 2).sum(axis=2))
        mb = np.sqrt((av ** 2).sum(axis=2))
        ok = (m0 > 1e-10) & (m1 > 1e-10) & (ma > 1e-10) & (mb > 1e-10)
        with np.errstate(invalid="ignore", divide="ignore"):
            cos3 = (e0 * e1).sum(axis=2) / (m0 * m1)
            cosu = (au * av).sum(axis=2) / (ma * mb)
        ang3 = np.arccos(np.clip(cos3, -1.0, 1.0))
        angu = np.arccos(np.clip(cosu, -1.0, 1.0))
        stretch = ok & (np.abs(ang3 - angu) > threshold)
        flagged = stretch.any(axis=1)
        for r in np.nonzero(flagged)[0]:
            bad.append(("face", int(ids[r])))

    if not bad:
        return None
    bad.sort(key=lambda item: item[1])
    return Finding("uv_stretch", "WARNING", len(bad), bad)


def check_uv_texel_density(snap: MeshSnapshot, tex_size: int = 2048,
                           target_td: float = 0.0, tolerance: float = 0.20,
                           unit_scale: float = 1.0) -> Optional[Finding]:
    """Texel density px/cm: TD = tex_size x sqrt(uv_area) / (sqrt(world_area)
    x 100 x unit_scale).  Aggregates over fan-triangulated UV contours and
    world-space triangles (world_matrix 3x3, translation irrelevant).

    count is 0 unless a *target_td* is set — then 1 when the deviation
    exceeds *tolerance* (fraction).  The Finding is returned even when clean
    so direct callers can read the density from ``metric``.  Vectorized per
    arity group."""
    import numpy as np
    wm = snap.world_matrix
    if len(wm) >= 11:
        M = np.array([[wm[0], wm[1], wm[2]],
                      [wm[4], wm[5], wm[6]],
                      [wm[8], wm[9], wm[10]]], dtype=np.float64)
    else:
        M = np.eye(3)

    nf = len(snap.face_verts)
    if not nf:
        return None
    P = np.asarray(snap.points, dtype=np.float64)
    if P.size == 0:
        return None
    face_uvs = snap.face_uvs
    n_common = min(nf, len(face_uvs))
    arity = np.fromiter((len(v) for v in snap.face_verts[:n_common]),
                        dtype=np.int64, count=n_common)
    has = np.fromiter((uvs is not None for uvs in face_uvs[:n_common]),
                      dtype=bool, count=n_common)

    uv_area = 0.0
    world_area = 0.0
    for n in np.unique(arity[has]):
        if n < 3:
            continue
        ids = np.nonzero((arity == n) & has)[0]
        if not ids.size:
            continue
        idx = np.fromiter((v for fi in ids for v in snap.face_verts[fi]),
                          dtype=np.int64, count=ids.size * n).reshape(ids.size, n)
        flat = np.fromiter((x for fi in ids for x in face_uvs[fi]),
                           dtype=np.float64, count=ids.size * 2 * n)
        uv = flat.reshape(ids.size, n, 2)
        poly = P[idx]
        p0 = poly[:, 0:1, :]
        p1 = poly[:, 1:n - 1, :]
        p2 = poly[:, 2:, :]
        u0 = uv[:, 0:1, :]
        ua = uv[:, 1:n - 1, :] - u0
        ub = uv[:, 2:, :] - u0
        uv_area += float(np.abs(ua[..., 0] * ub[..., 1]
                                - ua[..., 1] * ub[..., 0]).sum() * 0.5)

        e1 = (p1 - p0) @ M.T
        e2 = (p2 - p0) @ M.T
        cr = np.cross(e1, e2)
        world_area += float(np.sqrt((cr ** 2).sum(axis=2)).sum() * 0.5)

    if world_area < 1e-10 or uv_area < 1e-10:
        return None

    scale = unit_scale if unit_scale > 1e-10 else 1.0
    density = (tex_size * np.sqrt(uv_area)) / (np.sqrt(world_area) * 100.0 * scale)

    count = 0
    if target_td > 0.0:
        deviation = abs(density - target_td) / target_td
        count = 1 if deviation > tolerance else 0

    if target_td > 0.0:
        metric = "TD: %.2f / %.2f px/cm" % (density, target_td)
    else:
        metric = "TD: %.2f px/cm" % density
    return Finding("uv_texel_density", "WARNING", count, [], metric=metric)


def check_uv_material_udim(snap: MeshSnapshot) -> Optional[Finding]:
    """One UDIM tile must not contain UV shells from different material groups.

    Each island votes for its dominant tile by UV centroid; tiles holding
    islands of more than one material are flagged.  count = bad tiles.
    Elements: ("face", fi) for every face on a bad tile, plus
    ("minority", fi) for the faces of non-dominant materials on those tiles
    (the natural selection/fix target).  Requires the adapter to report
    face_mat; without it the rule is not applicable."""
    from math import floor, isfinite
    if not snap.face_mat or len(snap.face_mat) != len(snap.face_verts):
        return None
    p2i = uv_islands(snap)
    if p2i is None:
        return None
    n_islands = max(p2i) + 1
    island_votes = [dict() for _ in range(n_islands)]
    island_mats = [set() for _ in range(n_islands)]
    for fi, uvs in enumerate(snap.face_uvs):
        isl = p2i[fi]
        if isl < 0 or uvs is None or not uvs:
            continue
        island_mats[isl].add(snap.face_mat[fi])
        lt = len(uvs) // 2
        u_sum = sum(uvs[0::2])
        v_sum = sum(uvs[1::2])
        cu, cv = u_sum / lt, v_sum / lt
        if not (isfinite(cu) and isfinite(cv)):
            continue
        tile = (int(floor(cu)), int(floor(cv)))
        island_votes[isl][tile] = island_votes[isl].get(tile, 0) + 1

    island_tile = [max(d, key=d.get) if d else None for d in island_votes]
    tile_mats = {}
    tile_islands = {}
    for isl in range(n_islands):
        tile = island_tile[isl]
        if tile is None:
            continue
        tile_mats.setdefault(tile, set()).update(island_mats[isl])
        tile_islands.setdefault(tile, []).append(isl)

    bad_tiles = {t for t, mats in tile_mats.items() if len(mats) > 1}
    if not bad_tiles:
        return None

    island_polys = {}
    for fi, isl in enumerate(p2i):
        if isl >= 0:
            island_polys.setdefault(isl, []).append(fi)

    elements: List[tuple] = []
    for tile in bad_tiles:
        mat_counts = {}
        for isl in tile_islands[tile]:
            for fi in island_polys.get(isl, ()):
                mi = snap.face_mat[fi]
                mat_counts[mi] = mat_counts.get(mi, 0) + 1
        dominant = max(mat_counts, key=mat_counts.get)
        for isl in tile_islands[tile]:
            for fi in island_polys.get(isl, ()):
                elements.append(("face", fi))
                if snap.face_mat[fi] != dominant:
                    elements.append(("minority", fi))

    names = ", ".join("UDIM %d" % (1001 + t[0] + t[1] * 10)
                      for t in sorted(bad_tiles)[:3])
    metric = ("Mat/UDIM: %d tile%s (%s)"
              % (len(bad_tiles), "s" if len(bad_tiles) > 1 else "", names))
    return Finding("uv_material_udim", "BLOCKER", len(bad_tiles), elements,
                   metric=metric)


# ── UV padding (scene scope) ─────────────────────────────────────────────────
# Port of the addon's two-phase cross-object check (strangler 5a): islands of
# ALL snapshots are grouped by dominant UDIM tile, then a spatial-hash
# shell-to-shell pass plus an analytic tile-border pass run per tile.
# A Finding is produced for EVERY participating snapshot, including clean
# ones (count=0 carries the measured min border in metric) — run_scene_checks
# filters zero counts; direct callers read the OK metrics.

_PAD_TEX_SIZES = {0: 512, 1: 1024, 2: 2048, 3: 4096}


def _island_uv_points(snap: MeshSnapshot, max_polys: int, max_uv_verts: int):
    """Islands of one snapshot as (points, tile) lists, or a skip verdict.

    points — every finite UV corner of the island (corners repeat, matching
    the addon's phase-1 collection); tile — dominant tile by corner vote.
    Returns ("too_many_polys", None) over the poly guard, (None, None) when
    the snapshot has no usable UVs or exceeds max_uv_verts."""
    from math import floor, isfinite
    key = (max_polys, max_uv_verts)
    cached = getattr(snap, "_pad_islands", None)
    if cached is not None and cached[0] == key:
        return cached[1]
    p2i = uv_islands(snap)
    if p2i is None or not snap.face_verts:
        snap._pad_islands = (key, (None, None))
        return None, None
    if len(snap.face_verts) > max_polys:
        snap._pad_islands = (key, ("too_many_polys", None))
        return "too_many_polys", None
    n_islands = max(p2i) + 1
    island_uvs = [[] for _ in range(n_islands)]
    island_votes = [dict() for _ in range(n_islands)]
    total = 0
    for fi, uvs in enumerate(snap.face_uvs):
        isl = p2i[fi]
        if isl < 0 or uvs is None:
            continue
        for i in range(0, len(uvs), 2):
            u, v = uvs[i], uvs[i + 1]
            if not (isfinite(u) and isfinite(v)):
                continue
            island_uvs[isl].append((u, v))
            total += 1
            tile = (int(floor(u)), int(floor(v)))
            votes = island_votes[isl]
            votes[tile] = votes.get(tile, 0) + 1
    if total == 0 or total > max_uv_verts:
        snap._pad_islands = (key, (None, None))
        return None, None
    island_tile = [max(v, key=v.get) if v else (0, 0) for v in island_votes]
    pts = [p for p in island_uvs if p]
    tiles = [t for p, t in zip(island_uvs, island_tile) if p]
    snap._pad_islands = (key, (pts, tiles))
    return pts, tiles


def _tile_shell_flags(u, v, isl, inv, shell_thr, compute_min,
                      chunk_pairs=1_500_000):
    """Vectorized shell-to-shell pass for one UDIM tile.

    u, v — every island corner on the tile, isl — island index per corner.
    Returns (bad island mask, min cross-island distance² or inf).  Mirrors the
    reference loop: 27-cell neighbourhood, same-island excluded, both sides
    of a violating pair are marked."""
    import numpy as np
    n = int(u.size)
    bad = np.zeros((int(isl.max()) + 1) if n else 0, dtype=bool)
    if n == 0:
        return bad, float("inf")
    # Identical corners repeat across faces of the same island; a pair inside
    # one island never counts, so de-duplicating on (island, u, v) removes the
    # quadratic noise without changing distances to other islands.
    if n > 1:
        rows = np.stack([isl, u.view(np.int64), v.view(np.int64)], axis=1)
        _uniq, first = np.unique(rows, axis=0, return_index=True)
        if first.size < n:
            u = u[first]
            v = v[first]
            isl = isl[first]
            n = int(u.size)
    thr2 = shell_thr * shell_thr
    cx = np.floor(u * inv).astype(np.int64)
    cy = np.floor(v * inv).astype(np.int64)
    off = np.int64(1 << 20)
    span = np.int64(1 << 21)
    keys = (cx + off) * span + (cy + off)
    order = np.argsort(keys, kind="stable")
    sk = keys[order]
    su = u[order]
    sv = v[order]
    sis = isl[order]

    min_d2 = float("inf")
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            q = keys + np.int64(dx * span + dy)
            lo = np.searchsorted(sk, q, side="left")
            hi = np.searchsorted(sk, q, side="right")
            cnt = hi - lo
            if not int(cnt.sum()):
                continue
            step = max(1, min(4096, int(chunk_pairs // max(1, int(cnt.max())))))
            for s0 in range(0, n, step):
                s1 = min(n, s0 + step)
                c = cnt[s0:s1]
                tot = int(c.sum())
                if not tot:
                    continue
                st = np.cumsum(c) - c
                offs = np.arange(tot, dtype=np.int64) - np.repeat(st, c)
                j = np.repeat(lo[s0:s1], c) + offs
                i = np.repeat(np.arange(s0, s1, dtype=np.int64), c)
                d2 = (u[i] - su[j]) ** 2 + (v[i] - sv[j]) ** 2
                same = isl[i] == sis[j]
                viol = (~same) & (d2 < thr2)
                if viol.any():
                    np.logical_or.at(bad, isl[i[viol]], True)
                    np.logical_or.at(bad, sis[j[viol]], True)
                if compute_min:
                    cross = ~same
                    if cross.any():
                        m = float(d2[cross].min())
                        if m < min_d2:
                            min_d2 = m
    return bad, min_d2


def check_uv_padding_scene(snaps, tex_size: int = 4096, shell_px: int = 16,
                           tile_px: int = 8, max_polys: int = 50_000,
                           max_uv_verts: int = 200_000, islands=None):
    """Cross-object UV padding over a batch of snapshots (scene scope).

    Returns (findings, tile_stats):
      findings — {owner: Finding} for every participating snapshot; clean
        snapshots carry count=0 with the measured min border in metric.
      tile_stats — {tile: {n_islands, n_objects, min_border_px,
        min_shell_px, bad_shell, bad_tile}} for panel rendering.
    Snapshots without usable UVs (or over the guards) simply don't
    participate.  The per-tile pass is numpy: sorted cell keys + searchsorted
    neighbour queries (the z_fighting 0.13.0 recipe) instead of a per-corner
    Python loop."""
    import math
    import numpy as np
    findings = {}
    participants = {}   # owner → (island_points, island_tiles)
    for owner, snap in snaps.items():
        if islands is not None and owner in islands:
            # pre-extracted corners (incremental run): same contract as
            # _island_uv_points — ("too_many_polys", None), (None, None) or
            # (points, tiles)
            pts, tiles = islands[owner]
        else:
            pts, tiles = _island_uv_points(snap, max_polys, max_uv_verts)
        if pts == "too_many_polys":
            findings[owner] = Finding(
                "uv_padding", "INFO", 0, owner=owner,
                metric="UV Padding: mesh too complex (>%dk polys)"
                       % (max_polys // 1000))
            continue
        if pts is None:
            continue
        participants[owner] = (pts, tiles)
    if not participants:
        return findings, {}

    shell_thr = shell_px / tex_size
    tile_thr = tile_px / tex_size
    inv = 1.0 / max(shell_thr, 1e-9)

    # Step 1: group (owner, local island idx) by UDIM tile
    tile_islands = {}
    for owner, (pts, tiles) in participants.items():
        for i, tile in enumerate(tiles):
            tile_islands.setdefault(tile, []).append((owner, i))

    bad_shell_map = {owner: set() for owner in participants}
    bad_tile_map = {owner: set() for owner in participants}
    owner_min_border = {owner: float("inf") for owner in participants}
    tile_min_border = {}
    tile_min_shell = {}
    _SHELL_MIN_VERTS_GUARD = 20_000

    for tile, refs in tile_islands.items():
        tu, tv = tile

        u_parts, v_parts, isl_parts = [], [], []
        for local, (owner, idx) in enumerate(refs):
            arr = np.asarray(participants[owner][0][idx], dtype=np.float64)
            u_parts.append(arr[:, 0])
            v_parts.append(arr[:, 1])
            isl_parts.append(np.full(arr.shape[0], local, dtype=np.int64))
        if u_parts:
            u = np.concatenate(u_parts)
            v = np.concatenate(v_parts)
            isl = np.concatenate(isl_parts)
        else:
            u = v = np.empty(0)
            isl = np.empty(0, dtype=np.int64)

        has_multi = len(refs) > 1 or (
            len(refs) == 1 and len(participants[refs[0][0]][0]) > 1)
        total_v = int(u.size)
        compute_min = has_multi and total_v <= _SHELL_MIN_VERTS_GUARD

        # shell-to-shell: vectorized broad phase + exact distance
        min_d2 = float("inf")
        if has_multi and total_v:
            bad_local, min_d2 = _tile_shell_flags(
                u, v, isl, inv, shell_thr, compute_min)
            for local in np.nonzero(bad_local)[0]:
                owner, idx = refs[int(local)]
                bad_shell_map[owner].add(idx)

        tile_min_shell_px = (math.sqrt(min_d2) * tex_size
                             if compute_min and min_d2 < float("inf")
                             else None)

        # tile-border: min distance to the tile edge + violation marks
        min_bd_uv = 1.0
        if total_v:
            uf = u - tu
            vf = v - tv
            du = np.where(uf < 0.5, uf, 1.0 - uf)
            dv = np.where(vf < 0.5, vf, 1.0 - vf)
            d = np.minimum(du, dv)
            min_bd_uv = float(d.min())
            d_px = d * tex_size

            owner_ids = np.empty(total_v, dtype=np.int64)
            owner_index = {}
            for local, (owner, _idx) in enumerate(refs):
                owner_ids[isl == local] = owner_index.setdefault(
                    owner, len(owner_index))
            owner_mins = np.full(len(owner_index), np.inf)
            np.minimum.at(owner_mins, owner_ids, d_px)
            for owner, oid in owner_index.items():
                if owner_mins[oid] < owner_min_border[owner]:
                    owner_min_border[owner] = float(owner_mins[oid])

            near = (du < tile_thr) | (dv < tile_thr)
            if near.any():
                bad_tile_local = np.zeros(len(refs), dtype=bool)
                np.logical_or.at(bad_tile_local, isl, near)
                for local in np.nonzero(bad_tile_local)[0]:
                    owner, idx = refs[int(local)]
                    bad_tile_map[owner].add(idx)

        tile_min_border[tile] = min_bd_uv * tex_size
        tile_min_shell[tile] = tile_min_shell_px

    # findings per owner (elements = faces of bad islands, addon-style metric)
    for owner, (pts, tiles) in participants.items():
        bad = bad_shell_map[owner] | bad_tile_map[owner]
        snap = snaps[owner]
        mb = owner_min_border[owner]
        if bad:
            bad_faces = []
            p2i = uv_islands(snap)
            for fi, isl in enumerate(p2i):
                if isl in bad:
                    bad_faces.append(("face", fi))
            parts = []
            if bad_shell_map[owner]:
                parts.append("%d island%s close to shell (<%dpx)"
                             % (len(bad_shell_map[owner]),
                                "s" if len(bad_shell_map[owner]) != 1 else "",
                                shell_px))
            if bad_tile_map[owner]:
                parts.append("%d island%s close to border (<%dpx)"
                             % (len(bad_tile_map[owner]),
                                "s" if len(bad_tile_map[owner]) != 1 else "",
                                tile_px))
            metric = ("UV Padding: %d island%s — %s"
                      % (len(bad), "s" if len(bad) != 1 else "", ", ".join(parts)))
            findings[owner] = Finding("uv_padding", "INFO", len(bad), bad_faces,
                                      metric=metric, owner=owner)
        else:
            metric = ("UV Padding: OK — border min %.2fpx" % mb
                      if mb < float("inf") else "UV Padding: OK")
            findings[owner] = Finding("uv_padding", "INFO", 0, metric=metric,
                                      owner=owner)

    # per-tile statistics (panel rendering, same shape as the addon's)
    tile_stats = {}
    for tile, refs in tile_islands.items():
        tile_stats[tile] = {
            "n_islands": len(refs),
            "n_objects": len({owner for owner, _ in refs}),
            "min_border_px": tile_min_border.get(tile, 0.0),
            "min_shell_px": tile_min_shell.get(tile),
            "bad_shell": sum(1 for owner, idx in refs
                             if idx in bad_shell_map.get(owner, ())),
            "bad_tile": sum(1 for owner, idx in refs
                            if idx in bad_tile_map.get(owner, ())),
        }
    return findings, tile_stats


def check_uv_padding_batch(snaps, tex_size: int = 4096, shell_px: int = 16,
                           tile_px: int = 8, max_polys: int = 50_000,
                           max_uv_verts: int = 200_000, islands=None):
    """UV islands closer than shell_px to another island, or tile_px to the
    UDIM tile border (scene scope: one evaluation over a snapshot batch,
    findings carry owner).  *islands* may carry pre-extracted corners per
    owner — see :func:`check_uv_padding_scene`."""
    findings, _ = check_uv_padding_scene(snaps, tex_size, shell_px, tile_px,
                                         max_polys, max_uv_verts, islands)
    return [f for f in findings.values() if f.count > 0]

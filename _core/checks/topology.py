# -*- coding: utf-8 -*-
"""Pure topology evaluators: (MeshSnapshot, params) -> Finding | None.

Ported from the STUKACH addon implementations (strangler stage 2, 2026-10-03).
Findings carry index-based elements; adapters render native component strings.
lamina / starlike / missing_uvs / duplicate_verts are SELF-COMPUTED from the
snapshot geometry — no DCC-provided flags required.
"""
from __future__ import annotations

from typing import Optional

from ..model import MeshSnapshot, Finding, edge_length


def check_triangles(snap: MeshSnapshot) -> Optional[Finding]:
    """Triangular faces where the pipeline expects quads."""
    bad = [("face", fi) for fi, verts in enumerate(snap.face_verts) if len(verts) == 3]
    if not bad:
        return None
    return Finding("triangles", "WARNING", len(bad), bad)


def check_ngons(snap: MeshSnapshot) -> Optional[Finding]:
    """Faces with more than four vertices (n-gons)."""
    bad = [("face", fi) for fi, verts in enumerate(snap.face_verts) if len(verts) > 4]
    if not bad:
        return None
    return Finding("ngons", "BLOCKER", len(bad), bad)


def check_non_manifold(snap: MeshSnapshot) -> Optional[Finding]:
    """Non-manifold EDGES only (Blender-parity semantics).

    T-junction edges (shared by more than 2 faces) are the counted defect —
    they break subdivision, booleans and some exporters.  Wire edges
    (shared by no face — leftovers after internal-face deletion) are
    reported in the metric for visualisation but never count toward the
    verdict.  Open borders (one face) are intentional and belong to
    boundary_edges.  Vertex-fan and isolated-vertex defects are NOT part of
    this rule: isolated verts have their own rule (isolated_verts), and
    lamina faces belong to lamina (no double-counting)."""
    tj = [("edge", i) for i, conn in enumerate(snap.edge_conn) if conn > 2]
    wire = [i for i, conn in enumerate(snap.edge_conn) if conn == 0]
    if not tj:
        return None
    metric = "+ %d wire" % len(wire) if wire else ""
    return Finding("non_manifold", "BLOCKER", len(tj), tj, metric=metric)

def check_zero_area(snap: MeshSnapshot, threshold: float = 1e-10) -> Optional[Finding]:
    """Degenerate faces below the area *threshold* — collapsed geometry."""
    bad = [("face", fi) for fi, area in enumerate(snap.face_area) if area < threshold]
    if not bad:
        return None
    return Finding("zero_area", "BLOCKER", len(bad), bad)


def check_poles(snap: MeshSnapshot) -> Optional[Finding]:
    """N-poles (3 edges) and E-poles (5+) on INTERIOR vertices only.

    Boundary vertices are excluded: their reduced valence is topologically
    expected, not a pole (Blender-parity semantics)."""
    boundary_verts = set()
    for eid, conn in enumerate(snap.edge_conn):
        if conn <= 1:
            boundary_verts.update(snap.edges[eid])
    n_poles = e_poles = more_poles = 0
    bad = []
    for v, e_ids in snap.vert_edges().items():
        if v in boundary_verts:
            continue
        ne = len(e_ids)
        if ne == 3:
            n_poles += 1
            bad.append(("vert", v))
        elif ne == 5:
            e_poles += 1
            bad.append(("vert", v))
        elif ne > 5:
            more_poles += 1
            bad.append(("vert", v))
    if not bad:
        return None
    parts = []
    if n_poles:
        parts.append("%dN" % n_poles)
    if e_poles:
        parts.append("%dE" % e_poles)
    if more_poles:
        parts.append("%d+" % more_poles)
    return Finding("poles", "INFO", len(bad), bad, metric=" ".join(parts))


def check_isolated_verts(snap: MeshSnapshot) -> Optional[Finding]:
    """Vertices connected to neither an edge nor a face — cleanup leftovers."""
    referenced = set(snap.vert_edges().keys()) | set(snap.vert_faces().keys())
    bad = [("vert", v) for v in range(len(snap.points)) if v not in referenced]
    if not bad:
        return None
    return Finding("isolated_verts", "WARNING", len(bad), bad)


def check_boundary_edges(snap: MeshSnapshot) -> Optional[Finding]:
    """Edges with exactly one adjacent face — open borders of the shell."""
    bad = [("edge", eid) for eid, conn in enumerate(snap.edge_conn) if conn == 1]
    if not bad:
        return None
    return Finding("boundary_edges", "WARNING", len(bad), bad)


def _islands(snap: MeshSnapshot) -> list:
    """Union-find over the edge graph → island id per vertex index."""
    parent = list(range(len(snap.points)))

    def find(x):
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for a, b in snap.edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return [find(i) for i in range(len(parent))]


def check_duplicate_verts(snap: MeshSnapshot, merge_dist: float = 1e-5) -> Optional[Finding]:
    """Overlapping vertices within *merge_dist* that belong to ONE shell, or
    overlap an ORPHAN vertex (a vertex that belongs to NO face).

    Coincident verts of different shells (bolted plates, stacked parts) are
    intentional hard-surface practice and are NOT flagged (Blender-parity).
    An orphan point has no shell, so a pair where exactly one endpoint
    belongs to no face is always flagged — owned by export/wire leftovers
    and independent of loose-edge island assignment.  numpy grid hash — no
    scipy required.  Fast path is an x-sweep (a duplicate pair can never be
    farther apart than *merge_dist* along an axis); axis-dense meshes fall
    back to the grid pass."""
    import numpy as np
    n = len(snap.points)
    if n < 2:
        return None
    co = np.array(snap.points, dtype=np.float64)
    finite = np.isfinite(co).all(axis=1)
    reasonable = (np.abs(co) < 1e8).all(axis=1)
    valid = np.where(finite & reasonable)[0]
    if len(valid) < 2:
        return None
    p = co[valid]
    limit = max(merge_dist, 1e-12)

    # sweep along the axis with the smallest candidate window (a duplicate
    # pair can never be farther apart than *limit* along ANY axis)
    best = None
    for ax in (0, 1, 2):
        order = np.argsort(p[:, ax], kind="stable")
        coords = p[order, ax]
        lo = np.searchsorted(coords, coords - limit, side="left")
        hi = np.searchsorted(coords, coords + limit, side="right")
        counts = hi - lo
        total = int(counts.sum())
        if best is None or total < best[0]:
            best = (total, order, lo, counts)
    total, order, lo, counts = best
    ps = p[order]
    if total <= 2_000_000:
        starts = np.cumsum(counts) - counts
        offs = np.arange(total, dtype=np.int64) - np.repeat(starts, counts)
        jj = np.repeat(lo, counts) + offs
        ii = np.repeat(np.arange(len(ps)), counts)
        keep = ii != jj
        ii, jj = ii[keep], jj[keep]
        if not ii.size:
            return None
        d2 = ((ps[ii] - ps[jj]) ** 2).sum(axis=1)
        keep = d2 <= limit * limit
        if not keep.any():
            return None
        ia = valid[order[ii[keep]]]
        ib = valid[order[jj[keep]]]
    else:
        ia, ib = _dup_pairs_grid(co, valid, limit)
        if not ia.size:
            return None

    has_face = np.zeros(n, dtype=bool)
    for fvs in snap.face_verts:
        has_face[list(fvs)] = True

    islands = np.asarray(_islands(snap))
    # same shell, or one endpoint is an orphan (no face) — orphans carry no
    # shell, so shell filtering must not hide a coincident orphan
    same = (islands[ia] == islands[ib]) | (has_face[ia] != has_face[ib])
    if not same.any():
        return None
    # find_doubles semantics: the higher index is the copy that merges into
    # the surviving lower-index vertex — only it flags
    dup = np.unique(np.maximum(ia[same], ib[same]))
    bad = [("vert", int(i)) for i in dup]
    return Finding("duplicate_verts", "BLOCKER", len(bad), bad)


def _dup_pairs_grid(co, valid, limit):
    """Grid-hash fallback for axis-dense meshes: 27-cell neighbourhood,
    vectorized distance per bucket pair."""
    import numpy as np
    inv = 1.0 / limit
    grid = np.floor(co[valid] * inv).astype(np.int64)
    cells, inverse = np.unique(grid, axis=0, return_inverse=True)
    inverse = np.asarray(inverse).ravel()
    order = np.argsort(inverse, kind="stable")
    counts = np.bincount(inverse, minlength=len(cells))
    starts = np.concatenate(([0], np.cumsum(counts)[:-1]))
    buckets = {}
    for ci in range(len(cells)):
        key = (int(cells[ci, 0]), int(cells[ci, 1]), int(cells[ci, 2]))
        buckets[key] = valid[order[starts[ci]:starts[ci] + counts[ci]]]

    lim = limit * limit
    left, right = [], []
    for (cx, cy, cz), bucket in buckets.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    other = buckets.get((cx + dx, cy + dy, cz + dz))
                    if other is None:
                        continue
                    step = max(1, 65536 // max(1, other.size))
                    for s in range(0, bucket.size, step):
                        part = bucket[s:s + step]
                        d2 = ((co[part][:, None, :] - co[other][None, :, :]) ** 2).sum(-1)
                        ia, ib = np.nonzero(d2 <= lim)
                        if not ia.size:
                            continue
                        va = part[ia]
                        vb = other[ib]
                        keep = va != vb
                        if keep.any():
                            left.append(va[keep])
                            right.append(vb[keep])
    if not left:
        return np.empty(0, np.int64), np.empty(0, np.int64)
    return np.concatenate(left), np.concatenate(right)


def _lamina_mask(idx, npoints):
    """Rows whose contour repeats a vertex or an edge (vectorized)."""
    import numpy as np
    srt = np.sort(idx, axis=1)
    dup_vert = (np.diff(srt, axis=1) == 0).any(axis=1)
    nxt = np.roll(idx, -1, axis=1)
    keys = np.minimum(idx, nxt) * max(1, npoints) + np.maximum(idx, nxt)
    keys.sort(axis=1)
    return dup_vert | (np.diff(keys, axis=1) == 0).any(axis=1)


def check_lamina(snap: MeshSnapshot) -> Optional[Finding]:
    """Lamina faces — the contour repeats a vertex or traverses the same
    edge twice, so the face has zero thickness (isLamina analog, computed)."""
    import numpy as np
    nfaces = len(snap.face_verts)
    if nfaces == 0:
        return None
    arity = np.fromiter((len(v) for v in snap.face_verts),
                        dtype=np.int64, count=nfaces)
    npoints = len(snap.points)
    bad = []
    for n in np.unique(arity):
        if n < 2:
            continue
        ids = np.nonzero(arity == n)[0]
        idx = np.fromiter((v for fi in ids for v in snap.face_verts[fi]),
                          dtype=np.int64, count=ids.size * n).reshape(ids.size, n)
        mask = _lamina_mask(idx, npoints)
        for r in np.nonzero(mask)[0]:
            bad.append(("face", int(ids[r])))
    if not bad:
        return None
    bad.sort(key=lambda item: item[1])
    return Finding("lamina", "BLOCKER", len(bad), bad)


def check_zero_length_edges(snap: MeshSnapshot, tol: float = 1e-8) -> Optional[Finding]:
    """Edges at or below the length *tol* — degenerate geometry from merges/booleans."""
    bad = []
    pts = snap.points
    for i, (v0, v1) in enumerate(snap.edges):
        if edge_length(pts, (v0, v1)) <= tol:
            bad.append(("edge", i))
    if not bad:
        return None
    return Finding("zero_length_edges", "BLOCKER", len(bad), bad)


def _starlike_probe(p2):
    """Per-contour probes on a projected (F, n, 2) stack: outline crossing,
    zero-length edge, centroid visibility.  Returns a bad mask per face.

    Same per-face semantics as the reference loops (strict sign flips,
    exact-zero touches with the 1e-12 on-segment epsilon, ray-casting
    inside test, inner-side test against the contour orientation)."""
    import numpy as np
    x = p2[:, :, 0]
    y = p2[:, :, 1]
    n = x.shape[1]
    x1, y1 = x, y
    x2, y2 = np.roll(x, -1, axis=1), np.roll(y, -1, axis=1)

    zero_edge = (((x2 - x1) ** 2 + (y2 - y1) ** 2) <= 1e-12).any(axis=1)

    area2 = (x1 * y2 - x2 * y1).sum(axis=1)
    cx = x.mean(axis=1)
    cy = y.mean(axis=1)
    inside = np.zeros(x.shape[0], dtype=bool)
    if n > 2:
        ray = (y1 > cy[:, None]) != (y2 > cy[:, None])
        with np.errstate(divide="ignore", invalid="ignore"):
            xint = (x2 - x1) * (cy[:, None] - y1) / (y2 - y1) + x1
        inside = ((ray & (cx[:, None] < xint)).sum(axis=1) % 2) == 1
    orient = np.where(area2 > 0, 1.0, -1.0)
    cr = (x2 - x1) * (cy[:, None] - y1) - (y2 - y1) * (cx[:, None] - x1)
    inner_ok = ~((cr * orient[:, None]) < -1e-12).any(axis=1)
    sees_all = np.where(np.abs(area2) < 1e-12, True, inside & inner_ok)

    pairs = [(i, j) for i in range(n) for j in range(i + 2, n)
             if not (i == 0 and j == n - 1)]
    if pairs:
        ii = np.fromiter((p[0] for p in pairs), dtype=np.int64, count=len(pairs))
        jj = np.fromiter((p[1] for p in pairs), dtype=np.int64, count=len(pairs))
        a1x, a1y = x[:, ii], y[:, ii]
        a2x, a2y = x[:, (ii + 1) % n], y[:, (ii + 1) % n]
        b1x, b1y = x[:, jj], y[:, jj]
        b2x, b2y = x[:, (jj + 1) % n], y[:, (jj + 1) % n]

        def _cr(ox, oy, px, py, qx, qy):
            return (px - ox) * (qy - oy) - (py - oy) * (qx - ox)

        d1 = _cr(b1x, b1y, b2x, b2y, a1x, a1y)
        d2 = _cr(b1x, b1y, b2x, b2y, a2x, a2y)
        d3 = _cr(a1x, a1y, a2x, a2y, b1x, b1y)
        d4 = _cr(a1x, a1y, a2x, a2y, b2x, b2y)
        strict = (((d1 > 0) & (d2 < 0)) | ((d1 < 0) & (d2 > 0))) & \
                 (((d3 > 0) & (d4 < 0)) | ((d3 < 0) & (d4 > 0)))

        def _on(ax_, ay_, bx_, by_, px_, py_):
            return ((np.minimum(ax_, bx_) - 1e-12 <= px_) &
                    (px_ <= np.maximum(ax_, bx_) + 1e-12) &
                    (np.minimum(ay_, by_) - 1e-12 <= py_) &
                    (py_ <= np.maximum(ay_, by_) + 1e-12))

        touching = \
            ((d1 == 0) & _on(b1x, b1y, b2x, b2y, a1x, a1y)) | \
            ((d2 == 0) & _on(b1x, b1y, b2x, b2y, a2x, a2y)) | \
            ((d3 == 0) & _on(a1x, a1y, a2x, a2y, b1x, b1y)) | \
            ((d4 == 0) & _on(a1x, a1y, a2x, a2y, b2x, b2y))
        outline = (strict | touching).any(axis=1)
    else:
        outline = np.zeros(x.shape[0], dtype=bool)

    return zero_edge | outline | ~sees_all


def check_starlike(snap: MeshSnapshot,
                   zero_area_threshold: float = 1e-10) -> Optional[Finding]:
    """Non-starlike faces (quads and n-gons; tris cannot self-intersect).

    The contour is projected onto the face plane (dominant Newell axis
    dropped; degenerate normal → flattest vertex axis) and tested with
    outline-crossing, zero-edge and centroid-visibility probes.  Faces
    claimed by zero_area / lamina are excluded — one defect, one finding.
    Probes run vectorized per (arity, projection-axis) batch; the face-level
    semantics are the reference ones."""
    import numpy as np
    pts3 = np.asarray(snap.points, dtype=np.float64)
    nfaces = len(snap.face_verts)
    if nfaces == 0 or len(pts3) == 0:
        return None

    areas = np.asarray(snap.face_area, dtype=np.float64)
    if areas.size < nfaces:
        areas = np.concatenate([areas, np.full(nfaces - areas.size, np.inf)])
    zero_area = areas < zero_area_threshold

    arity = np.fromiter((len(v) for v in snap.face_verts),
                        dtype=np.int64, count=nfaces)
    candidates = np.nonzero((arity >= 4) & ~zero_area)[0]
    if candidates.size == 0:
        return None
    cand_arity = arity[candidates]

    bad = []
    for n in np.unique(cand_arity):
        ids = candidates[cand_arity == n]
        idx = np.fromiter((v for fi in ids for v in snap.face_verts[fi]),
                          dtype=np.int64, count=ids.size * n).reshape(ids.size, n)
        poly = pts3[idx]

        # lamina — the same rule check_lamina uses; those faces are skipped
        lamina = _lamina_mask(idx, len(pts3))

        # dominant Newell axis
        a = poly
        b = np.roll(poly, -1, axis=1)
        nx = ((a[..., 1] - b[..., 1]) * (a[..., 2] + b[..., 2])).sum(axis=1)
        ny = ((a[..., 2] - b[..., 2]) * (a[..., 0] + b[..., 0])).sum(axis=1)
        nz = ((a[..., 0] - b[..., 0]) * (a[..., 1] + b[..., 1])).sum(axis=1)
        norm2 = nx * nx + ny * ny + nz * nz
        axis = np.argmax(np.abs(np.stack((nx, ny, nz), axis=1)), axis=1)

        skip = lamina.copy()
        for row in np.nonzero(norm2 < 1e-20)[0]:
            p = poly[row]
            spreads = [p[:, k].max() - p[:, k].min() for k in range(3)]
            if sum(1 for s in spreads if s <= 1e-12) >= 2:
                skip[row] = True          # contour is a line — zero_area's domain
            else:
                axis[row] = int(np.argmin(spreads))

        for ax in (0, 1, 2):
            sel = (axis == ax) & ~skip
            if not sel.any():
                continue
            rows = np.nonzero(sel)[0]
            keep = tuple(k for k in range(3) if k != ax)
            p2 = poly[sel][:, :, keep]
            flags = _starlike_probe(p2)
            for r in np.nonzero(flags)[0]:
                bad.append(("face", int(ids[rows[r]])))

    if not bad:
        return None
    bad.sort(key=lambda item: item[1])
    return Finding("starlike", "WARNING", len(bad), bad)


def check_missing_uvs(snap: MeshSnapshot, zero_sq: float = 1e-12) -> Optional[Finding]:
    """Faces without usable UV mapping: no layer at all (adapter passes
    None), or every loop of the face sits at (0, 0) — unmapped leftovers."""
    bad = []
    for fi, uvs in enumerate(snap.face_uvs):
        if uvs is None:
            bad.append(("face", fi))
            continue
        # addon parity: a face counts as mapped unless EVERY loop sits at
        # (0, 0); NaN coordinates fail the <= test and read as mapped
        if all(u * u + v * v <= zero_sq
               for u, v in zip(uvs[0::2], uvs[1::2])):
            bad.append(("face", fi))
    if not bad:
        return None
    return Finding("missing_uvs", "WARNING", len(bad), bad)

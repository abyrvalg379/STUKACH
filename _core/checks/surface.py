# -*- coding: utf-8 -*-
"""Surface evaluators: aspect ratio, hard edges (tranche 2)."""
from __future__ import annotations

import math
from typing import Optional

from typing import Optional

from ..model import MeshSnapshot, Finding


def check_face_aspect_ratio(snap: MeshSnapshot, threshold: float = 6.0) -> Optional[Finding]:
    """Quad faces whose aspect ratio exceeds *threshold* (tris/ngons skip).

    ratio = max(avg_longer_pair, avg_shorter_pair) / min(...) over the two
    pairs of opposite quad edges."""
    pts = snap.points
    bad = []
    for fi, verts in enumerate(snap.face_verts):
        if len(verts) != 4:
            continue
        a, b, c, d = (pts[v] for v in verts)
        e0 = math.sqrt((a[0]-b[0])**2 + (a[1]-b[1])**2 + (a[2]-b[2])**2)
        e1 = math.sqrt((b[0]-c[0])**2 + (b[1]-c[1])**2 + (b[2]-c[2])**2)
        e2 = math.sqrt((c[0]-d[0])**2 + (c[1]-d[1])**2 + (c[2]-d[2])**2)
        e3 = math.sqrt((d[0]-a[0])**2 + (d[1]-a[1])**2 + (d[2]-a[2])**2)
        avg_a = (e0 + e2) * 0.5
        avg_b = (e1 + e3) * 0.5
        if avg_a < 1e-10 or avg_b < 1e-10:
            continue
        ratio = avg_a / avg_b if avg_a > avg_b else avg_b / avg_a
        if ratio > threshold:
            bad.append(("face", fi))
    if not bad:
        return None
    return Finding("face_aspect_ratio", "INFO", len(bad), bad)

# ── sharp edges (strangler 6b) ───────────────────────────────────────────────

def check_sharp_edges(snap: MeshSnapshot, threshold_deg: float = 60.0,
                      bevel_ratio: float = 0.005,
                      skip_custom_normals: bool = True) -> Optional[Finding]:
    """Sharp corners (dihedral >= *threshold_deg*) whose edge is still marked
    smooth — smooth shading across a sharp corner shades wrong.  Only MISSED
    sharp edges are flagged; already-marked ones are meaningless on hardsurf.

    Skips (user-approved 6a/6b semantics, from the Blender addon):
      * custom-normal-driven shading (``custom_normal_driven``) — the sharp
        flag does not affect the render there; a count=0 Finding with the
        skip metric is returned so direct callers can show it;
      * edges whose BOTH faces are flat-shaded — they render hard anyway;
      * bevel-aware (``bevel_ratio``): a smooth sharp edge hugging a NARROW
        strip face (face area / longest edge below *bevel_ratio* of the bbox
        diagonal, both LOCAL) is a deliberate chamfer.

    Manifold edges only (edge_conn == 2).  Maya parity: same angle math on
    edge_smooth; set bevel_ratio=0 to disable the bevel skip (the Maya build
    never had one).  Normals, strip data and the edge→faces map are built
    with numpy — no per-edge Python loop."""
    import numpy as np
    from math import cos, radians
    if skip_custom_normals and snap.custom_normal_driven:
        return Finding("sharp_edges", "WARNING", 0, [],
                       metric="skipped: shading is custom-normal driven")

    pts = snap.points
    if not pts or not snap.edges:
        return None
    n_faces = len(snap.face_verts)
    if not n_faces:
        return None
    npts = len(pts)
    P = np.asarray(pts, dtype=np.float64)
    n_conn = len(snap.edge_conn)
    n_smooth = len(snap.edge_smooth)

    have_face_smooth = len(snap.face_smooth) == n_faces
    f_smooth = np.asarray(snap.face_smooth, dtype=bool) if have_face_smooth else None

    arity = np.fromiter((len(v) for v in snap.face_verts),
                        dtype=np.int64, count=n_faces)
    groups = []
    for n in np.unique(arity):
        if n < 3:
            continue
        ids = np.nonzero(arity == n)[0]
        idx = np.fromiter((v for fi in ids for v in snap.face_verts[fi]),
                          dtype=np.int64, count=ids.size * n).reshape(ids.size, n)
        groups.append((n, ids, idx))
    if not groups:
        return None

    # per-face Newell normal, longest edge and (fallback) fan area
    normals = np.full((n_faces, 3), np.nan)
    area = np.asarray(snap.face_area, dtype=np.float64) if snap.face_area else np.zeros(0)
    if area.size < n_faces:
        area = np.concatenate([area, np.zeros(n_faces - area.size)])
    longest = np.zeros(n_faces)
    for n, ids, idx in groups:
        poly = P[idx]
        a = poly
        b = np.roll(poly, -1, axis=1)
        nx = ((a[..., 1] - b[..., 1]) * (a[..., 2] + b[..., 2])).sum(axis=1)
        ny = ((a[..., 2] - b[..., 2]) * (a[..., 0] + b[..., 0])).sum(axis=1)
        nz = ((a[..., 0] - b[..., 0]) * (a[..., 1] + b[..., 1])).sum(axis=1)
        length = np.sqrt(nx * nx + ny * ny + nz * nz)
        ok = length >= 1e-12
        if ok.any():
            normals[ids[ok]] = np.stack((nx[ok], ny[ok], nz[ok]), axis=1) / length[ok, None]
        longest[ids] = np.sqrt(((poly - b) ** 2).sum(axis=2)).max(axis=1)
        fix = area[ids] <= 0.0
        if fix.any():
            fan = poly[fix]
            c = fan[:, 0:1, :]
            cr = np.cross(fan[:, 1:-1, :] - c, fan[:, 2:, :] - c)
            area[ids[fix]] = 0.5 * np.sqrt((cr ** 2).sum(axis=2)).sum(axis=1)

    if bevel_ratio > 0.0:
        span = np.nanmax(P, axis=0) - np.nanmin(P, axis=0)
        diag = float(np.sqrt((span ** 2).sum()))
        if not np.isfinite(diag) or diag <= 1e-9:
            diag = 1.0
        strip_max = bevel_ratio * diag
        positive = longest > 0.0
        ratio = np.full(n_faces, np.inf)
        ratio[positive] = area[positive] / longest[positive]
        strip = positive & (ratio < strip_max)
    else:
        strip = np.zeros(n_faces, dtype=bool)

    # edge → faces from the corner walks (same map the lazy helper built)
    ea = np.fromiter((e[0] for e in snap.edges), dtype=np.int64, count=len(snap.edges))
    eb = np.fromiter((e[1] for e in snap.edges), dtype=np.int64, count=len(snap.edges))
    e_keys = np.minimum(ea, eb) * max(1, npts) + np.maximum(ea, eb)
    e_order = np.argsort(e_keys, kind="stable")
    e_sorted = e_keys[e_order]

    corner_keys = []
    corner_faces = []
    for n, ids, idx in groups:
        nxt = np.roll(idx, -1, axis=1)
        k = np.minimum(idx, nxt) * max(1, npts) + np.maximum(idx, nxt)
        corner_keys.append(k.ravel())
        corner_faces.append(np.repeat(ids, n))
    ck = np.concatenate(corner_keys)
    cf = np.concatenate(corner_faces)
    pos = np.searchsorted(e_sorted, ck)
    pos = np.clip(pos, 0, max(0, len(e_sorted) - 1))
    hit = e_sorted[pos] == ck
    eids = np.where(hit, e_order[pos], -1)
    keep_hit = eids >= 0
    eids = eids[keep_hit]
    cf = cf[keep_hit]
    if not eids.size:
        return None

    order = np.argsort(eids, kind="stable")
    eids = eids[order]
    cf = cf[order]
    uniq, starts, counts = np.unique(eids, return_index=True, return_counts=True)
    two = counts == 2
    uniq, starts = uniq[two], starts[two]
    if not uniq.size:
        return None
    f0 = cf[starts]
    f1 = cf[starts + 1]

    keep = uniq < min(n_conn, n_smooth)
    uniq, f0, f1 = uniq[keep], f0[keep], f1[keep]
    if not uniq.size:
        return None
    e_smooth = np.asarray(snap.edge_smooth, dtype=bool)[uniq]
    conn = np.asarray(snap.edge_conn)[uniq]
    keep = e_smooth & (conn == 2)
    if have_face_smooth:
        keep &= (f_smooth[f0] | f_smooth[f1])
    keep &= ~(strip[f0] | strip[f1])
    n0 = normals[f0]
    n1 = normals[f1]
    keep &= np.isfinite(n0).all(axis=1) & np.isfinite(n1).all(axis=1)
    dot = (n0 * n1).sum(axis=1)
    keep &= dot < cos(radians(threshold_deg))

    bad = [("edge", int(e)) for e in uniq[keep]]
    if not bad:
        return None
    bad.sort(key=lambda item: item[1])
    return Finding("sharp_edges", "WARNING", len(bad), bad)

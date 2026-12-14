# -*- coding: utf-8 -*-
"""Incremental-run support: content keys for cached rule results.

The incremental RUN re-evaluates only the objects (and rule groups) whose
inputs changed.  This module owns the *contract*: which snapshot fields feed
which rule group, how those fields are hashed deterministically, and how the
rule set (core version + enabled ids + params) is folded into every key.

It performs no I/O: the cache container (format, path, eviction) belongs to
the DCC adapters, which call these functions and store the digest -> result
records themselves.

Key design notes
----------------
* Hashes are over the *content* a rule reads, never over ids, names or the
  snapshot object identity — an unchanged mesh must hit from any session.
* NaN is canonicalised to one fixed bit pattern and -0.0 to +0.0: NaN != NaN
  would otherwise invalidate on every run regardless of the geometry.
* Object-scope results are cached per (object, group); scene-scope rule
  verdicts are never cached — only their per-object inputs are, so the batch
  always runs over the full set and stays trivially parity-equivalent.
"""
from __future__ import annotations

import hashlib
import json
from typing import Dict, Iterable, Optional, Sequence, Tuple

import numpy as np

from .model import Finding, MeshSnapshot
from .registry import RULES, SCENE_RULES
from . import __version__ as CORE_VERSION

# Bump when the field->group mapping or the encoding changes: every stored
# record then simply misses instead of being read under the new meaning.
SCHEMA = 2

_DIGEST_SIZE = 16
# canonical quiet NaN — one bit pattern for every NaN the DCC reports
_NAN = float(np.frombuffer(b"\x00\x00\x00\x00\x00\x00\xf8\x7f",
                           dtype=np.float64)[0])

# ── field groups ────────────────────────────────────────────────────────────
# group -> ((snapshot field, value kind), ...).  A kind is how the field is
# turned into canonical bytes; only the fields a group's rules actually read
# are listed, so e.g. a transform edit cannot invalidate topology records.

GROUPS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    # geometry, shading flags and the face adjacency every topology rule reads
    "geom": (
        ("points", "floats3"),
        ("face_verts", "ints_ragged"),
        ("edges", "ints"),
        ("edge_conn", "ints"),
        ("face_area", "floats"),
        ("edge_smooth", "bools"),
        ("face_smooth", "bools"),
        ("custom_normal_driven", "flag"),
    ),
    # UV data + the corner connectivity islands are built from; face_mat is
    # here because uv_material_udim maps faces to material slots
    "uv": (
        ("face_uvs", "optfloats"),
        ("uv_set_count", "optint"),
        ("face_verts", "ints_ragged"),
        ("points", "count"),
        ("face_mat", "ints"),
    ),
    # object placement alone: the transform rules read matrices and the pivot,
    # geometry is not their input (moving a vertex must not re-run them)
    "transform": (
        ("world_matrix", "floats"),
        ("local_matrix", "floats"),
        ("rotate_pivot", "floats3"),
    ),
    # world-space geometry: pivot-vs-bbox, texel density in world space and
    # the inter-object z-fighting input all measure placed geometry
    "world": (
        ("points", "floats3"),
        ("face_verts", "ints_ragged"),
        ("world_matrix", "floats"),
    ),
    # names and hierarchy context (naming conventions, shape names, parents)
    "name": (
        ("node", "text"),
        ("shape", "text"),
        ("short_name", "text"),
        ("shape_short", "text"),
        ("material_names", "texts"),
        ("parent_types", "texts"),
    ),
}

# rule id -> groups whose content the rule reads.  "census" is not a snapshot
# group: duplicated_names reads the scene-wide short-name census, which the
# adapter passes in separately (one hash per scene, not per object).
RULE_GROUPS: Dict[str, Tuple[str, ...]] = {
    # topology — pure geometry
    "triangles": ("geom",),
    "ngons": ("geom",),
    "non_manifold": ("geom",),
    "zero_area": ("geom",),
    "poles": ("geom",),
    "isolated_verts": ("geom",),
    "boundary_edges": ("geom",),
    "duplicate_verts": ("geom",),
    "lamina": ("geom",),
    "zero_length_edges": ("geom",),
    "starlike": ("geom",),
    # uv
    "missing_uvs": ("uv",),
    "uv_single_set": ("uv",),
    "uv_udim_bounds": ("uv",),
    "uv_micro_shell": ("uv",),
    "uv_overlap": ("uv",),
    "uv_stretch": ("geom", "uv"),
    "uv_texel_density": ("uv", "world"),
    "uv_material_udim": ("uv",),
    # transforms
    "origin_at_zero": ("transform",),
    "scale": ("transform",),
    "non_applied_transform": ("transform",),
    "uncentered_pivots": ("world", "transform"),
    # surface
    "face_aspect_ratio": ("geom",),
    "sharp_edges": ("geom",),
    # symmetry
    "symmetry_x": ("geom",),
    "symmetry_y": ("geom",),
    "symmetry_z": ("geom",),
    # scene context read per object
    "duplicated_names": ("name",),
    "shape_names": ("name",),
    "trailing_numbers": ("name",),
    "parent_geometry": ("name",),
    "mesh_data_naming": ("name",),
    "mat_suffix": ("name",),
    "mat_numbering": ("name",),
}

CENSUS_RULES = frozenset({"duplicated_names"})

# scene-scope rules: verdicts are recomputed every run; only these per-object
# inputs are cacheable
SCENE_INPUTS = {
    "uv_padding": "uv",          # island corners + tiles (_island_uv_points)
    "z_fighting_inter": "world",  # world-space face centroids + normals
}

assert set(RULE_GROUPS) == set(RULES), "RULE_GROUPS drifted from RULES"
assert set(SCENE_INPUTS) == set(SCENE_RULES), "SCENE_INPUTS drifted from SCENE_RULES"


# ── canonical encoding ──────────────────────────────────────────────────────

def _norm(a: np.ndarray) -> np.ndarray:
    """Canonical float64: NaN -> fixed pattern, -0.0 -> +0.0."""
    a = np.ascontiguousarray(a, dtype=np.float64)
    if a.size:
        nan = np.isnan(a)
        if nan.any():
            a = a.copy()
            a[nan] = _NAN
        zero = a == 0.0
        if zero.any():
            if not a.flags.writeable:
                a = a.copy()
            a[zero] = 0.0
    return a


def _ints(seq: Iterable) -> np.ndarray:
    return np.ascontiguousarray(np.asarray(list(seq), dtype=np.int64))


def _ints_ragged(seq: Iterable) -> Tuple[np.ndarray, np.ndarray]:
    """Corner index lists of mixed arity (face_verts): (counts, flat)."""
    rows = [np.asarray(row, dtype=np.int64) for row in seq]
    counts = np.asarray([r.size for r in rows], dtype=np.int64)
    flat = (np.concatenate(rows) if rows else
            np.zeros(0, dtype=np.int64))
    return counts, np.ascontiguousarray(flat)


def _floats(seq: Iterable) -> np.ndarray:
    return _norm(np.asarray(list(seq), dtype=np.float64))


def _floats3(seq: Iterable) -> np.ndarray:
    a = np.asarray(list(seq), dtype=np.float64)
    if a.size == 0:
        return np.zeros((0, 3), dtype=np.float64)
    return _norm(a).reshape(-1, 3)


def _optfloats(seq: Sequence) -> Tuple[np.ndarray, np.ndarray]:
    """None-aware face UV tuples: (present mask, concatenated values)."""
    present = np.fromiter((uv is not None for uv in seq), dtype=bool,
                          count=len(seq))
    flat = [x for uv in seq if uv is not None for x in uv]
    vals = _norm(np.asarray(flat, dtype=np.float64))
    return present, vals


def _bools(seq: Iterable) -> np.ndarray:
    return np.ascontiguousarray(np.asarray(list(seq), dtype=bool))


def _text(s: str) -> bytes:
    return (s or "").encode("utf-8", "surrogatepass")


def _texts(seq: Iterable) -> np.ndarray:
    raw = [_text(t) for t in seq]
    lengths = np.asarray([len(r) for r in raw], dtype=np.int64)
    return np.frombuffer(b"".join(raw), dtype=np.uint8), lengths


def _feed(h, tag: str, payload) -> None:
    """Length-prefixed feed: no two different payloads can alias."""
    if isinstance(payload, tuple) and len(payload) == 2 and \
            isinstance(payload[1], np.ndarray):
        head = (payload[0].tobytes() + payload[1].tobytes())
    elif isinstance(payload, np.ndarray):
        head = payload.tobytes()
    elif isinstance(payload, (bytes, bytearray)):
        head = bytes(payload)
    else:                                    # pragma: no cover - defensive
        head = repr(payload).encode("utf-8")
    h.update(tag.encode("ascii"))
    h.update(len(head).to_bytes(8, "little"))
    h.update(head)


def _encode(h, kind: str, value) -> None:
    if kind == "floats3":
        a = _floats3(value)
        _feed(h, "shape", np.asarray(a.shape, dtype=np.int64))
        _feed(h, "v", a)
    elif kind == "ints":
        a = _ints(value)
        _feed(h, "shape", np.asarray(a.shape, dtype=np.int64))
        _feed(h, "v", a)
    elif kind == "ints_ragged":
        counts, flat = _ints_ragged(value)
        _feed(h, "counts", counts)
        _feed(h, "v", flat)
    elif kind == "floats":
        a = _floats(value)
        _feed(h, "shape", np.asarray(a.shape, dtype=np.int64))
        _feed(h, "v", a)
    elif kind == "bools":
        a = _bools(value)
        _feed(h, "shape", np.asarray(a.shape, dtype=np.int64))
        _feed(h, "v", a)
    elif kind == "optfloats":
        present, vals = _optfloats(value)
        _feed(h, "p", present)
        _feed(h, "v", vals)
    elif kind == "optint":
        _feed(h, "o", b"\xff" if value is None else
              np.asarray([int(value)], dtype=np.int64).tobytes())
    elif kind == "count":
        _feed(h, "n", np.asarray([len(value)], dtype=np.int64).tobytes())
    elif kind == "flag":
        _feed(h, "f", b"\x02" if value is None else (b"\x01" if value else b"\x00"))
    elif kind == "text":
        _feed(h, "s", _text(value))
    elif kind == "texts":
        _feed(h, "t", _texts(value))
    else:                                    # pragma: no cover - defensive
        raise ValueError("unknown field kind: %r" % (kind,))


def _jsonable(params) -> str:
    def _fallback(obj):
        if isinstance(obj, (set, frozenset)):
            return sorted(obj, key=repr)
        return repr(obj)
    return json.dumps(params or {}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, default=_fallback)


# ── public key API ──────────────────────────────────────────────────────────

def ruleset_id(core_version: Optional[str] = None,
               enabled: Optional[Iterable[str]] = None,
               params: Optional[dict] = None,
               extra: Optional[dict] = None) -> str:
    """Digest of everything that is not mesh content: core version, the
    enabled rule set, per-rule params and adapter-provided extras (addon
    version, rule-implementation switches).  Changes here invalidate all."""
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    _feed(h, "schema", str(SCHEMA).encode("ascii"))
    _feed(h, "core", (core_version or CORE_VERSION).encode("ascii"))
    ids = sorted(RULES) if enabled is None else sorted(set(enabled))
    _feed(h, "enabled", "|".join(ids).encode("utf-8"))
    # severity lives in the registry, not in the record: fold it in so a
    # severity edit cannot resurrect results stamped under the old one
    _feed(h, "severity", "|".join(
        "%s=%s" % (r, RULES[r][0]) for r in sorted(RULES)).encode("utf-8"))
    _feed(h, "params", _jsonable(params).encode("ascii"))
    _feed(h, "extra", _jsonable(extra).encode("ascii"))
    return h.hexdigest()


def _field_arrays(snap: MeshSnapshot, group: str) -> Dict[str, object]:
    """One group's field values taken from a snapshot.  Ragged/UV fields are
    pre-encoded exactly as the encoders build them, so the snapshot path and
    the array path share one byte layout."""
    out = {}
    for name, kind in GROUPS[group]:
        value = getattr(snap, name)
        if kind == "ints_ragged":
            out[name] = _ints_ragged(value)
        elif kind == "optfloats":
            out[name] = _optfloats(value)
        else:
            out[name] = value
    return out


def group_key_arrays(group: str, ruleset: str, arrays: Dict[str, object]) -> str:
    """Content digest from pre-extracted field values (numpy allowed).

    Produces exactly the bytes of :func:`group_key`, so a DCC adapter can hash
    raw arrays (foreach_get output) without building a snapshot first — the
    prerequisite for skipping the snapshot when a record hits.  Ragged fields
    arrive as ``(counts, flat)`` and UV fields as ``(present, values)``, which
    is what :func:`_field_arrays` returns."""
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    _feed(h, "schema", str(SCHEMA).encode("ascii"))
    _feed(h, "ruleset", ruleset.encode("ascii"))
    _feed(h, "group", group.encode("ascii"))
    for name, kind in GROUPS[group]:
        value = arrays[name]
        if kind == "ints_ragged":
            counts, flat = value
            _feed(h, "counts", np.ascontiguousarray(counts, dtype=np.int64))
            _feed(h, "v", np.ascontiguousarray(flat, dtype=np.int64))
        elif kind == "optfloats":
            present, vals = value
            _feed(h, "p", np.ascontiguousarray(present, dtype=bool))
            _feed(h, "v", _norm(np.asarray(vals, dtype=np.float64)))
        else:
            _encode(h, kind, value)
    return h.hexdigest()


def group_key(snap: MeshSnapshot, group: str, ruleset: str) -> str:
    """Content digest of one field group of *snap* under *ruleset*.

    A snapshot may carry ``field_arrays`` — the raw arrays its heavy fields
    were read from (see :func:`group_key_arrays`).  When the group is there,
    it is hashed straight from the arrays: reading the snapshot's Python
    lists would force an adapter that materialises them lazily to build data
    nothing consumes on a cache hit."""
    arrays = getattr(snap, "field_arrays", None)
    if arrays is not None:
        prepared = arrays.get(group)
        if prepared is not None:
            return group_key_arrays(group, ruleset, prepared)
    return group_key_arrays(group, ruleset, _field_arrays(snap, group))


def census_key(short_names: Optional[Dict[str, int]]) -> str:
    """Scene-wide short-name census digest (duplicated_names input)."""
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    _feed(h, "schema", str(SCHEMA).encode("ascii"))
    pairs = sorted((short_names or {}).items())
    _feed(h, "names", "|".join("%s\t%d" % kv for kv in pairs).encode(
        "utf-8", "surrogatepass"))
    return h.hexdigest()


def object_keys(snap: MeshSnapshot, ruleset: str, *,
                census: Optional[str] = None,
                groups: Optional[Iterable[str]] = None) -> Dict[str, str]:
    """{group: digest} for the requested groups (default: all snapshot groups
    used by rules).  The census digest is folded into no snapshot group — key
    it separately per rule via :func:`record_key`."""
    wanted = list(GROUPS) if groups is None else list(groups)
    return {g: group_key(snap, g, ruleset) for g in wanted}


def record_key(groups: Dict[str, str], rule_id: str,
               census: Optional[str] = None) -> str:
    """Cache key of one (object, rule) result: the digests of the groups that
    rule reads, plus the scene census for the rules that read it.  The rule id
    is part of the key: two rules may share a group without sharing a result."""
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    _feed(h, "rule", rule_id.encode("ascii"))
    for g in RULE_GROUPS[rule_id]:
        _feed(h, "group:" + g, groups[g].encode("ascii"))
    if rule_id in CENSUS_RULES:
        _feed(h, "census", (census or "").encode("ascii"))
    return h.hexdigest()


def scene_input_key(snap: MeshSnapshot, rule_id: str, ruleset: str,
                    guards: Sequence = ()) -> str:
    """Cache key of a scene rule's per-object input (island corners for
    uv_padding, world centroids/normals for z-fighting).

    *guards* are the parameters that change the extracted input itself
    (e.g. max_polys / max_uv_verts); thresholds that only filter the batch
    (shell_px, normal_dot) are deliberately absent — they must not drop the
    cached input."""
    group = SCENE_INPUTS[rule_id]
    h = hashlib.blake2b(digest_size=_DIGEST_SIZE)
    _feed(h, "input", group_key(snap, group, ruleset).encode("ascii"))
    _feed(h, "guards", _jsonable(list(guards)).encode("ascii"))
    _feed(h, "rule", rule_id.encode("ascii"))
    return h.hexdigest()


def rules_in_group(group: str) -> Tuple[str, ...]:
    """Rule ids whose result depends on *group* (adapter-side bookkeeping)."""
    return tuple(sorted(r for r, gs in RULE_GROUPS.items() if group in gs))


# ── scene-rule inputs ───────────────────────────────────────────────────────
# Padding and inter-object Z-fighting verdicts are recomputed every run; only
# their per-object extraction is cached.  A cached input must mean exactly what
# the extractor returned, so the payloads keep the sentinels of the extractors.

def encode_scene_input(rule_id: str, value) -> bytes:
    """Serialise one per-object scene-rule input (see SCENE_INPUTS)."""
    import io
    buf = io.BytesIO()
    if rule_id == "uv_padding":
        pts, tiles = value
        if pts == "too_many_polys":
            mode, rows = 1, []
        elif pts is None:
            mode, rows = 2, []
        else:
            mode = 0
            rows = [np.asarray(p, dtype=np.float64).reshape(-1, 2) for p in pts]
        counts = np.asarray([r.shape[0] for r in rows], dtype=np.int64)
        flat = (np.concatenate(rows) if rows
                else np.zeros((0, 2), dtype=np.float64))
        np.savez(buf, mode=np.asarray([mode], dtype=np.int64), counts=counts,
                 flat=flat,
                 tiles=np.asarray(tiles or [], dtype=np.int64).reshape(-1, 2))
    elif rule_id == "z_fighting_inter":
        fid, normals, centroids = value
        np.savez(buf, fid=np.asarray(fid, dtype=np.int64),
                 normals=np.asarray(normals, dtype=np.float64).reshape(-1, 3),
                 centroids=np.asarray(centroids,
                                      dtype=np.float64).reshape(-1, 3))
    else:                                    # pragma: no cover - defensive
        raise ValueError("unknown scene rule: %r" % (rule_id,))
    return buf.getvalue()


def decode_scene_input(rule_id: str, blob: bytes):
    """Inverse of :func:`encode_scene_input` — same shape as the extractor's."""
    import io
    data = np.load(io.BytesIO(blob), allow_pickle=False)
    if rule_id == "uv_padding":
        mode = int(data["mode"][0])
        if mode == 1:
            return "too_many_polys", None
        if mode == 2:
            return None, None
        counts = data["counts"]
        flat = data["flat"]
        offsets = np.concatenate([[0], np.cumsum(counts)])
        pts = [flat[offsets[i]:offsets[i + 1]] for i in range(len(counts))]
        tiles = [tuple(int(x) for x in row) for row in data["tiles"]]
        return pts, tiles
    if rule_id == "z_fighting_inter":
        return data["fid"], data["normals"], data["centroids"]
    raise ValueError("unknown scene rule: %r" % (rule_id,))  # pragma: no cover


def scene_ruleset() -> str:
    """Ruleset digest for scene-rule inputs.  Deliberately independent of the
    batch thresholds (shell_px, normal_dot, texture size): they filter the
    batch, they do not change the extracted input."""
    return ruleset_id(enabled=sorted(SCENE_INPUTS))


# ── records + incremental runner ────────────────────────────────────────────
# A record holds one rule result for one object: count, element indices and
# the metric string.  Severity is never stored — the registry stays the single
# source of truth.  A clean rule stores a "clean" marker, otherwise it would
# miss on every run and the cache would only cover violations.

_CLEAN = b'{"clean":1}'
_SEVERITY_RANK = {"BLOCKER": 0, "WARNING": 1, "INFO": 2}
_ELEMENT_TYPES = ("face", "edge", "vert")
_ELEMENT_CODE = {name: i for i, name in enumerate(_ELEMENT_TYPES)}
# record layout: b"S2" | u32 header length | json header | type bytes | int64 indices
# A JSON element list costs a parse per cached rule per object; with findings
# of thousands of elements that overhead dwarfed the rule it replaced.
_REC_MAGIC = b"S2"


def encode_finding(finding) -> bytes:
    """Serialise a rule result for the cache (None/zero count = clean)."""
    if finding is None or finding.count <= 0:
        return _CLEAN
    n = len(finding.elements)
    types = bytearray(n)
    idx = np.empty(n, dtype=np.int64)
    for k, (t, i) in enumerate(finding.elements):
        types[k] = _ELEMENT_CODE.get(t, 0)
        idx[k] = int(i)
    header = json.dumps({
        "rule": finding.rule,
        "count": int(finding.count),
        "metric": finding.metric or "",
        "owner": finding.owner or "",
        "n": n,
    }, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return (_REC_MAGIC + len(header).to_bytes(4, "little") + header
            + bytes(types) + idx.tobytes())


def decode_finding(blob: bytes):
    """Record bytes -> Finding | None (severity left empty on purpose)."""
    if blob == _CLEAN:
        return None
    if not blob.startswith(_REC_MAGIC):      # defensive: pre-binary record
        rec = json.loads(blob.decode("ascii"))
        if rec.get("clean"):
            return None
        return Finding(rule=rec["rule"], severity="", count=int(rec["count"]),
                       elements=[(str(t), int(i)) for t, i in
                                 rec.get("elements") or []],
                       metric=rec.get("metric", ""),
                       owner=rec.get("owner", ""))
    hlen = int.from_bytes(blob[2:6], "little")
    header = json.loads(blob[6:6 + hlen].decode("ascii"))
    body = blob[6 + hlen:]
    n = int(header["n"])
    types = body[:n]
    idx = np.frombuffer(body[n:n + 8 * n], dtype=np.int64)
    return Finding(rule=header["rule"], severity="",
                   count=int(header["count"]),
                   elements=[(_ELEMENT_TYPES[c], int(i))
                             for c, i in zip(types, idx)],
                   metric=header.get("metric", ""),
                   owner=header.get("owner", ""))


def run_checks_incremental(snap: MeshSnapshot, enabled=None, params=None,
                           store=None, *, census: Optional[str] = None,
                           ruleset: Optional[str] = None,
                           stats: Optional[dict] = None) -> list:
    """Object-scope rules with a result cache — same output as
    :func:`stukach_core.registry.run_checks`.

    *store* is any object with ``get(key) -> bytes | None`` and
    ``put(key, payload)`` (see :mod:`stukach_core.store`).  With ``store=None``
    nothing is cached and the call is a plain full evaluation.  *census* is the
    :func:`census_key` of the scene the snapshot was taken from — required for
    ``duplicated_names`` to hit; other rules ignore it.

    Returns non-clean findings sorted exactly like ``run_checks``.  *stats*, if
    given, receives hits/misses/rules/groups for diagnostics and tests."""
    params = params or {}
    ids = [r for r in RULES if enabled is None or r in enabled]
    rs = ruleset or ruleset_id(enabled=ids, params=params)

    needed = set()
    for rule_id in ids:
        needed.update(RULE_GROUPS[rule_id])
    groups = {g: group_key(snap, g, rs) for g in needed}

    hits = misses = 0
    findings = []
    for rule_id in ids:
        severity, evaluator, defaults = RULES[rule_id]
        key = record_key(groups, rule_id, census)
        blob = store.get(key) if store is not None else None
        if blob is None:
            merged = dict(defaults)
            merged.update(params.get(rule_id, {}))
            blob = encode_finding(evaluator(snap, **merged))
            if store is not None:
                store.put(key, blob)
            misses += 1
        else:
            hits += 1
        finding = decode_finding(blob)
        if finding is not None:
            finding.severity = severity
            findings.append(finding)

    findings.sort(key=lambda f: (_SEVERITY_RANK[f.severity], -f.count))
    if stats is not None:
        stats.update({"rules": len(ids), "hits": hits, "misses": misses,
                      "groups": sorted(needed)})
    return findings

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

from ._core import incremental as _inc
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
    pkey = (rule_id, tuple(sorted(params.items())))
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

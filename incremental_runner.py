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


def cache_dir():
    """Configured cache directory, or None when caching is disabled."""
    env = os.environ.get(ENV_DIR)
    if env is not None:
        return None if env.strip() in ("", "0") else env
    try:
        import bpy
        return bpy.utils.user_resource('CACHE', path='stukach')
    except Exception:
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

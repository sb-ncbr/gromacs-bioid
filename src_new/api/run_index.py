"""Cached per-run summaries for the run list and the admin page.

results.json files are 1-5 MB on NFS; listing runs used to parse every one
of them on every request. Summaries are cached per process and a file is
read again only when its size or mtime changes (finished runs never do).

Each request still stats every run's results.json. Under shared-storage
load a stat took ~0.15 s, so 310 runs in a row took 50 s and the main page
hung (2026-11-17); they are issued in parallel now (0.5 s in the same
conditions), and so are the reads of changed files.

2026-11-29: the summaries are also kept on disk (<runs>/_index/<run id>.json,
keyed by the results.json size and mtime). The memory cache is per process
and empty after every restart; with ~10,000 campaign runs a cold scan read
~30 GB of results.json in each of the API's processes and the admin page
waited for minutes. A fresh process now reads the small index files and
parses only results.json files that changed. _index is not a run (skipped
here, refused by /files, outside the run download).
"""
from __future__ import annotations

import functools
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from src_new.completeness import gaps, state
from src_new.identification.outcomes import user_warnings
from src_new.retries import lane_of

from . import large_json, retention
from .security import valid_run_id

_lock = threading.Lock()
_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
#: Stats in flight at once (cheap, latency-bound).
_IO_THREADS = 32
#: Changed results.json files read and parsed at once. Each is 1-5 MB and
#: several times that once parsed; 32 at once in each of the API's worker
#: processes, with mdval's runs changing all the time, pushed the API pod
#: to its memory limit and it was OOM-killed (2026-11-17).
_READ_THREADS = 4


def _summary(run_id: str, data: dict[str, Any]) -> dict[str, Any]:
    pipeline = data.get("pipeline") if isinstance(data.get("pipeline"), dict) else {}
    errors = data.get("critical_errors") or []
    first_error = None
    if errors and isinstance(errors[0], dict):
        first_error = str(errors[0].get("message") or errors[0].get("code") or "")[:300]
    return {
        "run_id": run_id,
        "status": pipeline.get("status", "unknown"),
        "run_name": pipeline.get("run_name"),
        "input_kind": pipeline.get("input_kind"),
        "preset": pipeline.get("preset"),
        "created_at": data.get("created_at") or "",
        "started_at": pipeline.get("started_at"),
        "finished_at": pipeline.get("finished_at"),
        "updated_at": data.get("updated_at"),
        "warning_count": len(user_warnings(data.get("warnings"))),
        "error": first_error,
        "retention": retention.describe(data),
        "has_owner_token": bool(pipeline.get("owner_token_sha256")),
        "queue": lane_of(pipeline),
        "attempt": len(pipeline.get("attempts") or []) + 1,
        "retry_at": (pipeline.get("retry") or {}).get("at") if pipeline.get("status") == "retry_scheduled" else None,
        "incomplete": sum(g["count"] for g in gaps(data)),
        **state(data),  # 2026-11-21 (mdval audit item 7): completeness, partial_stages
        "superseded_by": pipeline.get("superseded_by"),
        # internal (never returned by public routes)
        "_pipeline": {k: pipeline.get(k) for k in ("creator_ip", "creator_ip_hash")},
    }


#: Bump when _summary's fields change: older index files are then ignored.
SUMMARY_VERSION = 1
INDEX_DIR = "_index"


def _index_path(runs_dir: Path, name: str) -> Path:
    return runs_dir / INDEX_DIR / f"{name}.json"


#: A results.json this large that changed this recently belongs to a run still
#: writing it: its previous summary is kept rather than parsing the file again
#: on every listing (2026-12-01: a running mdval run, 272 MB, rewritten every
#: few minutes). The summary catches up once the file stops changing.
_BUSY_LARGE_S = 600


def _busy_large(key: tuple[int, int]) -> bool:
    import time
    return key[0] > large_json.INLINE_MAX_BYTES and time.time() - key[1] / 1e9 < _BUSY_LARGE_S


def _load_index(path: Path, key: tuple[int, int]):
    """The stored summary when it was made from this exact results.json (or,
    for a large file its run is still writing, from an earlier version)."""
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if stored.get("v") != SUMMARY_VERSION:
        return None
    if stored.get("key") != list(key) and not _busy_large(key):
        return None
    return stored.get("summary")


def _store_index(path: Path, key: tuple[int, int], summary: dict[str, Any]) -> None:
    """Best effort: a read-only or full volume only costs the next process a re-read."""
    try:
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"v": SUMMARY_VERSION, "key": list(key), "summary": summary}),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _stat(path: Path):
    try:
        return path.stat()
    except OSError:
        return None


def _summary_of(name: str, data: Any) -> dict[str, Any] | None:
    return _summary(name, data) if isinstance(data, dict) else None


def _read(name: str, path: Path):
    # 2026-11-29: a very large results.json is parsed in a child process
    # (large_json.py: a long parse here got the API worker killed)
    try:
        return large_json.load(path, functools.partial(_summary_of, name))
    except (OSError, ValueError):
        return None


def summaries(runs_dir: Path) -> list[dict[str, Any]]:
    """One summary per run directory (unreadable or malformed runs skipped)."""
    try:
        entries = list(os.scandir(runs_dir))
    except FileNotFoundError:
        return []
    names = [e.name for e in entries
             if not e.name.startswith((".", "_")) and valid_run_id(e.name) and e.is_dir()]
    paths = {name: runs_dir / name / "results.json" for name in names}
    with ThreadPoolExecutor(_IO_THREADS) as pool:
        stats = dict(zip(names, pool.map(_stat, paths.values())))
        found: dict[str, dict[str, Any]] = {}
        stale: dict[str, tuple[int, int]] = {}
        for name in names:
            st = stats[name]
            if st is None:
                continue
            key = (st.st_size, st.st_mtime_ns)
            with _lock:
                hit = _cache.get(name)
            if hit and (hit[0] == key or _busy_large(key)):
                found[name] = hit[1]
            else:
                stale[name] = key
    # stale in this process: the index file first (a few KB), results.json
    # only when the run changed since the index was written
    with ThreadPoolExecutor(_IO_THREADS) as pool:
        indexed = dict(zip(stale, pool.map(lambda n: _load_index(_index_path(runs_dir, n), stale[n]), stale)))
    for name, summary in indexed.items():
        if summary is not None:
            with _lock:
                _cache[name] = (stale[name], summary)
            found[name] = summary
    changed = [n for n in stale if indexed.get(n) is None]
    with ThreadPoolExecutor(_READ_THREADS) as readers:
        for name, summary in zip(changed, readers.map(_read, changed, [paths[n] for n in changed])):
            if summary is None:
                continue
            with _lock:
                _cache[name] = (stale[name], summary)
            found[name] = summary
            _store_index(_index_path(runs_dir, name), stale[name], summary)
    with _lock:
        gone = set(_cache) - set(found)
        for name in gone:
            _cache.pop(name, None)
    for name in gone:  # a deleted run takes its index file with it
        try:
            _index_path(runs_dir, name).unlink()
        except OSError:
            pass
    return [found[name] for name in names if name in found]


#: Requests that list runs (the front page's "my annotations", queue
#: positions) share one scan for this long. With ~16,000 run folders a scan
#: stats every results.json and took 1-4 s; the front page polls the list
#: several times on load (2026-12-10).
_SHARED_MAX_AGE_S = 5.0
_shared_lock = threading.Lock()
_shared: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def shared_summaries(runs_dir: Path, max_age_s: float = _SHARED_MAX_AGE_S) -> list[dict[str, Any]]:
    """summaries(), reused for max_age_s across callers; one scan at a time
    per process (a caller arriving during a scan waits for its result)."""
    import time
    key = str(runs_dir)
    with _shared_lock:
        hit = _shared.get(key)
        if hit and time.monotonic() - hit[0] < max_age_s:
            return hit[1]
        out = summaries(runs_dir)
        _shared[key] = (time.monotonic(), out)
        return out


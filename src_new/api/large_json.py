"""Reading very large results.json files in the API without stalling it (2026-11-29).

json.loads holds the GIL for the whole parse (~1 s per 50 MB). uvicorn's
supervisor pings each worker process every 0.5 s and kills one that does not
answer within 5 s; a worker thread parsing a 382 MB results.json (an mdval run)
was killed mid-parse 11 times in 5 hours. The reaper runs in a worker and
restarts with a full sweep, so it never finished one: automatic retries waited
for hours and the g2 campaign stalled at its retry-waiting cap.

load(path, extract) returns extract(parsed JSON). A file over INLINE_MAX_BYTES
is parsed in a child process (one at a time per worker), which returns only
the extract, so extract must be a picklable top-level function (or a
functools.partial of one) and its result small.
"""
from __future__ import annotations

import fcntl
import json
import multiprocessing
import os
import tempfile
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

INLINE_MAX_BYTES = int(os.environ.get("BAT3_INLINE_JSON_MAX_MB", "32")) * 2**20
CHILD_TIMEOUT_S = 900
_child_lock = threading.Lock()
#: 2026-12-01: one child parse at a time in the whole container, not per
#: worker process. A running mdval run rewrote a 272 MB results.json; the
#: API's four workers each parsed it in a child at once (several GB each)
#: and the pod was OOM-killed eight times in two hours.
_CHILD_LOCK_PATH = os.path.join(tempfile.gettempdir(), "bat3-large-json.lock")


def _parse_and_extract(path: str, extract: Callable[[Any], T]) -> T:
    return extract(json.loads(Path(path).read_text(encoding="utf-8")))


def _in_child(path: str, extract: Callable[[Any], T]) -> T:
    return _parse_and_extract(path, extract)


def load(path: Path, extract: Callable[[Any], T]) -> T:
    """extract(json of path). OSError / ValueError as for an inline parse (a child
    that dies, e.g. out of memory, or runs out of time raises ValueError)."""
    if path.stat().st_size <= INLINE_MAX_BYTES:
        return _parse_and_extract(str(path), extract)
    with _child_lock, open(_CHILD_LOCK_PATH, "a") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
            try:
                return pool.submit(_in_child, str(path), extract).result(timeout=CHILD_TIMEOUT_S)
            except (BrokenProcessPool, TimeoutError) as exc:
                raise ValueError(f"{path}: not parsed in a child process ({type(exc).__name__})") from exc

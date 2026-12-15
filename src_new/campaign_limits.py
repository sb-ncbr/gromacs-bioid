"""Campaign limits on the repository queue, set on the admin page.

scripts/campaign_rerun.py (one BioID run per campaign entry, e.g. a rerun of
an earlier campaign) reads <runs>/_settings/campaign_limits.json on every loop, so a change
here takes effect within a minute, without restarting the campaign:

  max_in_flight   runs queued or running at once
  max_waiting     runs waiting for an automatic retry at once; at the cap no
                  new entry is submitted (a long outage of a database then
                  slows the campaign instead of sending every entry into it)

The live campaigns are read from <data root>/rerun-<arm>/state.json (the
runner's own state), for the admin page only.
"""
from __future__ import annotations

import collections
import json
import os
from pathlib import Path
from typing import Any, Optional

LIMITS_FILE = "_settings/campaign_limits.json"
DEFAULTS = {"max_in_flight": 32, "max_waiting": 128}
RANGES = {"max_in_flight": (1, 256), "max_waiting": (0, 2048)}


def _runs_dir(runs_dir: Optional[Path] = None) -> Path:
    return Path(runs_dir or os.environ.get("BAT3_RUNS_DIR", "runs"))


def limits(runs_dir: Optional[Path] = None) -> dict[str, int]:
    try:
        stored = json.loads((_runs_dir(runs_dir) / LIMITS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    return {k: stored[k] if isinstance(stored.get(k), int) and not isinstance(stored.get(k), bool) else v
            for k, v in DEFAULTS.items()}


def set_limits(change: dict[str, Any], runs_dir: Optional[Path] = None) -> dict[str, int]:
    """Validate and store; ValueError on an unknown key or a value out of range."""
    new = limits(runs_dir)
    for key, value in change.items():
        if key not in DEFAULTS:
            raise ValueError(f"unknown setting {key!r}")
        lo, hi = RANGES[key]
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise ValueError(f"{key} must be a whole number from {lo} to {hi}")
        new[key] = value
    path = _runs_dir(runs_dir) / LIMITS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    tmp.write_text(json.dumps(new, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return new


def campaigns(data_root: Optional[Path] = None) -> list[dict[str, Any]]:
    """Each campaign arm's progress from its runner state (rerun-<arm>/state.json)."""
    root = Path(data_root or os.environ.get("VALIDATION_DATA_ROOT", "/data/validation"))
    out = []
    try:
        dirs = sorted(d for d in root.iterdir() if d.name.startswith("rerun-") and d.is_dir())
    except OSError:
        return out
    for d in dirs:
        state = d / "state.json"
        try:
            entries = json.loads(state.read_text(encoding="utf-8"))
            mtime = state.stat().st_mtime
        except (OSError, ValueError):
            continue
        counts = collections.Counter(str((r or {}).get("status") or "busy") for r in entries.values())
        done = sum(n for s, n in counts.items() if s.startswith("done:"))
        out.append({"arm": d.name[len("rerun-"):], "updated_at": mtime, "entries": len(entries),
                    "done": done, "submitted": counts.get("submitted", 0),
                    "waiting_retry": counts.get("waiting_retry", 0),
                    "failed": counts.get("done:failed", 0), "lost": counts.get("lost", 0),
                    "rejected": counts.get("rejected", 0)})
    return out

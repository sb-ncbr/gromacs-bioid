"""The API's submit-time input check reads names and sizes only: hashing
multi-GB trajectories over NFS made each g2 submission take 2-50 s inside
the request handler (2026-11-28). The worker's own discovery still hashes."""
import hashlib
from pathlib import Path

import pytest

from src_new.input.discovery import inspect_directory, select_best_file_combination

GRO = ("t\n    1\n    1ALA      N    1   1.110   0.613   1.000\n"
       "   3.00000   3.00000   3.00000\n")


def _bundle_dir(tmp_path: Path) -> Path:
    d = tmp_path / "input"
    d.mkdir()
    (d / "conf.gro").write_text(GRO)
    (d / "topol.top").write_text("[ system ]\nt\n")
    return d


def test_checksums_skipped_on_request_same_decision(tmp_path):
    d = _bundle_dir(tmp_path)
    full = inspect_directory(d)
    light = inspect_directory(d, checksums=False)
    assert all(f.checksum == hashlib.sha256(f.path.read_bytes()).hexdigest() for f in full.files)
    assert all(f.checksum == "" for f in light.files)
    assert [(f.path, f.file_type, f.role, f.size_bytes) for f in light.files] == \
           [(f.path, f.file_type, f.role, f.size_bytes) for f in full.files]
    assert select_best_file_combination(light).selected_strategy == \
           select_best_file_combination(full).selected_strategy


def test_submit_check_does_not_hash(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from src_new.api.routes import runs

    # counted, not raised: _input_check accepts the run on any checker error
    calls = []
    real = hashlib.sha256
    monkeypatch.setattr(hashlib, "sha256", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert runs._input_check(_bundle_dir(tmp_path)) == (None, None)
    assert calls == []

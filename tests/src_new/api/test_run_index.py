"""Run list summaries (src_new/api/run_index.py): cached, re-read on change."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from src_new.api import run_index


def write(runs: Path, rid: str, status: str = "success", name: str | None = None) -> None:
    d = runs / rid
    d.mkdir(parents=True, exist_ok=True)
    (d / "results.json").write_text(json.dumps(
        {"created_at": "2026-11-17T10:00:00+00:00", "pipeline": {"status": status, "run_name": name}}))


def by_id(runs: Path) -> dict[str, dict]:
    return {s["run_id"]: s for s in run_index.summaries(runs)}


def test_summaries_follow_the_runs_directory(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    for i in range(40):  # more runs than I/O threads
        write(runs, f"run-{i}")
    write(runs, "busy", status="running")
    (runs / "_expired").mkdir()
    (runs / "no-results").mkdir()
    (runs / "broken").mkdir()
    (runs / "broken" / "results.json").write_text("{not json")
    assert set(by_id(runs)) == {f"run-{i}" for i in range(40)} | {"busy"}

    reads = []
    real = run_index._read
    monkeypatch.setattr(run_index, "_read", lambda n, p: reads.append(n) or real(n, p))
    write(runs, "busy", status="success", name="now with a longer name")
    shutil.rmtree(runs / "run-0")
    got = by_id(runs)
    assert got["busy"]["status"] == "success" and "run-0" not in got
    assert sorted(reads) == ["broken", "busy"]  # unchanged runs come from the cache


def test_a_fresh_process_reads_the_index_not_the_results(tmp_path, monkeypatch):
    # 2026-11-29: after an API restart the memory cache is empty; with ~10,000
    # campaign runs re-parsing every results.json kept the admin page waiting
    runs = tmp_path / "runs"
    for i in range(10):
        write(runs, f"run-{i}", name=f"n{i}")
    first = by_id(runs)
    assert len(list((runs / "_index").glob("*.json"))) == 10
    run_index._cache.clear()  # a new process
    reads = []
    real = run_index._read
    monkeypatch.setattr(run_index, "_read", lambda n, p: reads.append(n) or real(n, p))
    assert by_id(runs) == first and reads == []
    # a run that changed since its index was written is parsed again
    run_index._cache.clear()
    write(runs, "run-3", status="failed", name="changed")
    got = by_id(runs)
    assert reads == ["run-3"] and got["run-3"]["status"] == "failed"
    # an index from an older summary format is ignored
    run_index._cache.clear()
    reads.clear()
    p = runs / "_index" / "run-4.json"
    stored = json.loads(p.read_text())
    p.write_text(json.dumps(dict(stored, v=0)))
    by_id(runs)
    assert reads == ["run-4"]
    # a deleted run loses its index file; _index itself is never listed as a run
    shutil.rmtree(runs / "run-5")
    assert "run-5" not in by_id(runs) and not (runs / "_index" / "run-5.json").exists()
    assert "_index" not in by_id(runs)


def test_a_large_file_still_being_written_keeps_its_summary(tmp_path, monkeypatch):
    """2026-12-01: a running mdval run rewrote a 272 MB results.json every few
    minutes; every listing parsed it again (and the API ran out of memory)."""
    import os
    import time
    from src_new.api import large_json
    runs = tmp_path / "runs"
    write(runs, "mdval", status="running", name="first")
    assert by_id(runs)["mdval"]["run_name"] == "first"
    monkeypatch.setattr(large_json, "INLINE_MAX_BYTES", 10)  # "large" from here on
    reads = []
    real = run_index._read
    monkeypatch.setattr(run_index, "_read", lambda n, p: reads.append(n) or real(n, p))
    write(runs, "mdval", status="running", name="second")
    assert by_id(runs)["mdval"]["run_name"] == "first" and reads == []
    run_index._cache.clear()  # a fresh process: the index file serves it too
    assert by_id(runs)["mdval"]["run_name"] == "first" and reads == []
    old = time.time() - 3600  # the file stopped changing: read once
    os.utime(runs / "mdval" / "results.json", (old, old))
    assert by_id(runs)["mdval"]["run_name"] == "second" and reads == ["mdval"]


def test_list_requests_share_one_scan(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    write(runs, "a")
    scans = []
    real = run_index.summaries
    monkeypatch.setattr(run_index, "summaries", lambda d: scans.append(d) or real(d))
    first = run_index.shared_summaries(runs)
    write(runs, "b")
    assert run_index.shared_summaries(runs) == first and len(scans) == 1  # within max age: reused
    assert {s["run_id"] for s in run_index.shared_summaries(runs, max_age_s=0)} == {"a", "b"}
    assert len(scans) == 2

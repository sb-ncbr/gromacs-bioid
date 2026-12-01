"""large_json: very large results.json files are parsed in a child process (2026-11-29)."""

from __future__ import annotations

import functools
import json

import pytest

from src_new.api import large_json, retention, run_index, run_reaper


def _payload(run_id="r1", status="success"):
    return {"pipeline": {"run_id": run_id, "status": status,
                         "finished_at": "2026-01-01T00:00:00+00:00"},
            "created_at": "2026-01-01T00:00:00+00:00", "warnings": [], "critical_errors": [],
            "data": {"blob": ["x" * 100] * 50}}


@pytest.fixture
def tiny_limit(monkeypatch):
    calls = []
    real = large_json._parse_and_extract

    def inline_spy(path, extract):
        calls.append(path)
        return real(path, extract)
    monkeypatch.setattr(large_json, "INLINE_MAX_BYTES", 1000)
    monkeypatch.setattr(large_json, "_parse_and_extract", inline_spy)
    return calls


def test_large_file_is_parsed_in_a_child_with_the_same_result(tmp_path, tiny_limit):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(_payload()))
    assert path.stat().st_size > large_json.INLINE_MAX_BYTES
    # the spy is patched in this process only: the child runs the real function
    assert large_json.load(path, run_reaper._pipeline_of)["status"] == "success"
    assert tiny_limit == []
    small = tmp_path / "small.json"
    small.write_text(json.dumps({"pipeline": {"status": "running"}}))
    assert large_json.load(small, run_reaper._pipeline_of) == {"status": "running"}
    assert tiny_limit == [str(small)]


def test_child_errors_surface_like_inline_ones(tmp_path, tiny_limit):
    path = tmp_path / "results.json"
    path.write_text("{" + " " * 2000)
    with pytest.raises(ValueError):
        large_json.load(path, run_reaper._pipeline_of)
    assert run_reaper.read_pipeline(path) is None


def test_callers_read_large_files_through_the_child(tmp_path, tiny_limit):
    run = tmp_path / "r1"
    run.mkdir()
    (run / "results.json").write_text(json.dumps(_payload()))
    assert run_reaper.read_run_status(run / "results.json") == "success"
    summary = run_index._read("r1", run / "results.json")
    assert summary == run_index._summary("r1", _payload())
    fields = large_json.load(run / "results.json", retention._expiry_fields)
    assert retention.expires_at(fields) == retention.expires_at(_payload())
    assert tiny_limit == []


def test_full_sweep_reads_the_status_from_the_head(tmp_path, monkeypatch):
    run = tmp_path / "r1"
    run.mkdir()
    (run / "results.json").write_text(json.dumps(_payload()))
    monkeypatch.setattr(run_reaper, "read_pipeline", lambda p: pytest.fail("full parse"))
    assert run_reaper.sweep(tmp_path, set(), {})["errors"] == 0


def test_partial_is_picklable_for_the_child():
    import pickle
    pickle.dumps(functools.partial(run_index._summary_of, "r1"))
    pickle.dumps(retention._expiry_fields)


def test_requeue_of_a_large_run_reads_it_in_the_child(tmp_path, tiny_limit, monkeypatch):
    from src_new import cancellation, retries
    monkeypatch.setattr(cancellation, "is_cancelled", lambda *a, **k: False)
    run = tmp_path / "r1"
    run.mkdir()
    doc = _payload(status="retry_scheduled")
    doc["pipeline"]["retry"] = {"attempt": 1, "reason": "incomplete", "at": 0, "gaps": []}
    (run / "results.json").write_text(json.dumps(doc))
    sent = []
    assert retries.requeue(run, enqueue=lambda *a: sent.append(a))
    assert tiny_limit == [] and len(sent) == 1
    fresh = json.loads((run / "results.json").read_text())
    assert fresh["pipeline"]["attempts"][0]["attempt"] == 1 and "data" not in fresh
    assert json.loads((run / "attempts" / "1" / "results.json").read_text()) == doc


def test_one_child_parse_at_a_time_across_processes(tmp_path, monkeypatch):
    """The lock is a file lock, held by the whole container's workers (2026-12-01)."""
    import fcntl
    from src_new.api import large_json
    monkeypatch.setattr(large_json, "_CHILD_LOCK_PATH", str(tmp_path / "lock"))
    monkeypatch.setattr(large_json, "INLINE_MAX_BYTES", 1)
    big = tmp_path / "r.json"
    big.write_text('{"a": 1}')
    with open(tmp_path / "lock", "a") as other:  # another worker holds it
        fcntl.flock(other, fcntl.LOCK_EX)
        import threading
        done = []
        t = threading.Thread(target=lambda: done.append(large_json.load(big, dict)))
        t.start()
        t.join(1.0)
        assert done == []  # waiting for the other worker
        fcntl.flock(other, fcntl.LOCK_UN)
    t.join(60)
    assert done == [{"a": 1}]

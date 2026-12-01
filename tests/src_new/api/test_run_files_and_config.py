"""2026-11-30 (UI pass, b92): file sizes on the run's file list, the run's
preset and tunable settings on /status, and results.json through /files
without the submitter's address or the owner's token digest."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src_new.api.main import app

REPO = Path(__file__).resolve().parents[3]
PIPELINE = {"name": "BAT3", "status": "success", "preset": "fast",
            "creator_ip": "192.0.2.7", "creator_ip_hash": "ab" * 16,
            "owner_token_sha256": "cd" * 32}


@pytest.fixture
def run(tmp_path: Path, monkeypatch):
    runs_dir = tmp_path / "runs"
    d = runs_dir / "run-1"
    (d / "attempts" / "1").mkdir(parents=True)
    doc = json.dumps({"pipeline": PIPELINE, "data": {}})
    (d / "results.json").write_text(doc)
    (d / "attempts" / "1" / "results.json").write_text(doc)
    (d / "input").mkdir()
    (d / "input" / "x.pdb").write_bytes(b"A" * 1234)
    shutil.copy(REPO / "config.ini", d / "config.ini")
    monkeypatch.setenv("BAT3_RUNS_DIR", str(runs_dir))
    return d


def test_file_list_carries_sizes(run):
    with TestClient(app) as client:
        body = client.get("/api/v1/runs/run-1/files").json()
    assert "input/x.pdb" in body["files"]
    assert body["sizes"]["input/x.pdb"] == 1234
    assert set(body["sizes"]) == set(body["files"])


def test_status_carries_preset_and_tunable_config(run):
    with TestClient(app) as client:
        body = client.get("/api/v1/runs/run-1/status").json()
    assert body["preset"] == "fast"
    assert body["config"] and "identifiers" in body["config"]
    flat = json.dumps(body["config"])
    assert "service_url" not in flat and "/app/databases" not in flat


def test_status_without_config_ini(run):
    (run / "config.ini").unlink()
    with TestClient(app) as client:
        assert client.get("/api/v1/runs/run-1/status").json()["config"] is None


@pytest.mark.parametrize("path", ["results.json", "attempts/1/results.json"])
def test_results_json_through_files_is_redacted(run, path):
    with TestClient(app) as client:
        r = client.get(f"/files/run-1/{path}")
    assert r.status_code == 200
    assert r.headers["content-security-policy"].startswith("sandbox")
    pipeline = r.json()["pipeline"]
    assert pipeline["preset"] == "fast"
    for key in ("creator_ip", "creator_ip_hash", "owner_token_sha256"):
        assert key not in pipeline


def test_unreadable_results_json_is_left_to_the_static_mount(run):
    """Only a parseable results.json is answered by the redaction; anything
    else falls through to /files as before. (The static mount itself is
    bound once per process at startup, so it is not exercised here.)"""
    from src_new.api.main import _redacted_results
    (run / "results.json").write_text("{not json")
    assert _redacted_results("/files/run-1/results.json") is None
    assert _redacted_results("/files/run-1/attempts/1/results.json") is not None


def test_a_too_large_results_json_is_refused_not_parsed(run, monkeypatch):
    """2026-12-01: a 272 MB results.json parsed per request took the API pod down."""
    from src_new.api.routes import runs
    monkeypatch.setattr(runs, "MAX_REQUEST_RESULTS_BYTES", 10)
    with TestClient(app) as client:
        r = client.get("/api/v1/runs/run-1/status")
    assert r.status_code == 413 and "too large" in r.json()["detail"]


def test_a_large_results_json_downloads_streamed_and_redacted(run, monkeypatch):
    from src_new.api.routes import runs
    monkeypatch.setattr(runs, "LARGE_RESULTS_BYTES", 10)
    monkeypatch.setattr(runs, "MAX_REQUEST_RESULTS_BYTES", 10)  # the API does not parse it
    with TestClient(app) as client:
        r = client.get("/api/v1/runs/run-1/download/results.json")
    assert r.status_code == 200
    pipeline = r.json()["pipeline"]
    assert pipeline["preset"] == "fast"
    assert all(pipeline[k] is None for k in ("creator_ip", "creator_ip_hash", "owner_token_sha256"))

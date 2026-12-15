"""campaign_rerun.py end to end against the real API app (Celery stubbed):
entries with the reference arm are submitted to the repository queue with
their input in place, followed to a terminal status and collected as
results-<arm>.json; a second pass resumes (409) instead of resubmitting."""
import importlib.util
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
spec = importlib.util.spec_from_file_location("campaign_rerun", os.path.join(SCRIPTS, "campaign_rerun.py"))
cr = importlib.util.module_from_spec(spec)
sys.modules["campaign_rerun"] = cr
spec.loader.exec_module(cr)

PDB = b"ATOM      1  N   ALA A   1      10.000  10.000  10.000  1.00  0.00           N\nEND\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    runs, data = tmp_path / "runs", tmp_path / "validation"
    runs.mkdir()
    for eid in ("7", "12", "30"):
        (data / eid / "input").mkdir(parents=True)
        (data / eid / "input" / "structure.pdb").write_bytes(PDB)
        (data / eid / "results-g1.json").write_text("{}")
    (data / "99" / "input").mkdir(parents=True)  # no reference arm: not part of the campaign
    (data / "30" / "input" / "structure.pdb").unlink()  # empty input -> rejected
    monkeypatch.setenv("BAT3_RUNS_DIR", str(runs))
    monkeypatch.setenv("BAT3_CAMPAIGN_INPUT_ROOT", str(data))
    sent = []
    monkeypatch.setattr("src_new.api.routes.runs.run_pipeline_task.apply_async",
                        lambda *a, **k: sent.append(k["kwargs"]["run_id"]))
    from src_new.api import queue_tokens
    from src_new.api.main import app
    token = queue_tokens.create(runs, "repository")
    monkeypatch.setenv("BIOID_QUEUE_TOKEN", token)
    return runs, data, sent, TestClient(app, base_url="http://api", client=("10.42.0.9", 1))


def _finish(runs, run_id, status="success"):
    p = runs / run_id / "results.json"
    d = json.loads(p.read_text())
    d["pipeline"]["status"] = status
    d["tasks"] = {"verify_results": {"status": "success"}}
    p.write_text(json.dumps(d))


def _runner(world, *extra):
    runs, data, _sent, client = world
    args = ["--arm", "arm2", "--api", "http://api", "--data-root", str(data),
            "--runs-dir", str(runs), "--poll-s", "0", "--report-s", "0", *extra]
    r = cr.Runner(_parse(args))
    r.session = client  # the API app instead of the network
    return r


def _parse(argv):
    """The argparse namespace main() builds (Runner swapped out)."""
    captured = {}

    class _R:
        def __init__(self, a):
            captured["a"] = a

        def run(self):
            pass
    orig = cr.Runner
    cr.Runner = _R
    try:
        cr.main(argv)
    finally:
        cr.Runner = orig
    return captured["a"]


def test_rerun_submits_in_place_collects_and_resumes(world):
    runs, data, sent, _client = world
    r = _runner(world)
    assert cr.campaign_entries(data, "results-g1.json") == ["7", "12", "30"]
    # first pass: submit, then the runs "finish" and a second loop collects
    r.args.max_in_flight = 10
    for entry in ("7", "12", "30"):
        r.submit(entry)
    assert sorted(sent) == ["arm2-12", "arm2-7"]
    assert r.state.entries["30"]["status"] == "rejected"
    assert (runs / "arm2-7" / "input" / "structure.pdb").is_symlink()
    _finish(runs, "arm2-7")
    _finish(runs, "arm2-12", "failed")
    r.run()
    assert r.state.entries["7"]["status"] == "done:success"
    assert r.state.entries["12"]["status"] == "done:failed"
    assert json.loads((data / "7" / "results-arm2.json").read_text())["pipeline"]["status"] == "success"
    # resume: a fresh runner with a lost state still finds the existing runs (409)
    r.state.path.unlink()
    r2 = _runner(world)
    r2.run()
    assert len(sent) == 2  # nothing resubmitted
    assert r2.state.entries["7"]["status"] == "done:success"


def test_dry_run_lists_entries(world, capsys):
    r = _runner(world, "--dry-run", "--limit", "2")
    r.run()
    out = json.loads(capsys.readouterr().out)
    assert out == {"entries": 2, "first": ["7", "12"], "example_run_id": "arm2-7"}


def test_a_run_waiting_for_its_retry_frees_its_slot(world, monkeypatch):
    # Runs waiting an hour for their automatic retry (a service outage) must
    # not hold every slot and stall the campaign.
    runs, data, sent, _client = world
    r = _runner(world, "--max-in-flight", "1")
    r.submit("7")
    p = runs / "arm2-7" / "results.json"
    d = json.loads(p.read_text())
    d["pipeline"]["status"] = "retry_scheduled"
    p.write_text(json.dumps(d, indent=2))
    seen = []

    def tick(_s):
        seen.append({e: x["status"] for e, x in r.state.entries.items()})
        _finish(runs, "arm2-7")
        if (runs / "arm2-12").exists():
            _finish(runs, "arm2-12")
    monkeypatch.setattr(cr.time, "sleep", tick)
    r.run()
    assert seen[0]["7"] == "waiting_retry" and seen[0]["12"] == "submitted"
    assert sorted(sent) == ["arm2-12", "arm2-7"]
    assert r.state.entries["7"]["status"] == r.state.entries["12"]["status"] == "done:success"


def test_busy_api_does_not_leave_an_entry_without_status(world, monkeypatch):
    # A 429 used to leave {"run_id": ...} without a status in the state, and
    # the next loop crashed on it (KeyError: 'status').
    runs, data, sent, client = world
    r = _runner(world)

    class Busy:
        status_code = 429
        text = "busy"
    monkeypatch.setattr(r.session, "post", lambda *a, **k: Busy())
    assert r.submit("7") == "busy"
    assert r.state.entries["7"]["status"] == "busy"
    r.state.save()
    # a state file written before the fix loads with the entry pending again
    r.state.path.write_text(json.dumps({"12": {"run_id": "arm2-12"}}))
    assert cr.State(r.state.path).entries["12"]["status"] == "busy"


def test_limits_come_from_the_admin_settings(world, monkeypatch):
    # the admin page writes <runs>/_settings/campaign_limits.json; the runner
    # reads it every loop (no restart), the command line is the fallback
    runs, data, sent, _client = world
    r = _runner(world, "--max-in-flight", "5", "--max-waiting", "7")
    assert r.limits() == (5, 7)
    (runs / "_settings").mkdir(exist_ok=True)
    (runs / "_settings" / "campaign_limits.json").write_text(json.dumps({"max_in_flight": 40, "max_waiting": 96}))
    assert r.limits() == (40, 96)
    (runs / "_settings" / "campaign_limits.json").write_text("{not json")
    assert r.limits() == (5, 7)


def test_a_full_waiting_cap_stops_new_submissions(world, monkeypatch):
    runs, data, sent, _client = world
    r = _runner(world, "--max-in-flight", "5", "--max-waiting", "1")
    r.submit("7")
    p = runs / "arm2-7" / "results.json"
    d = json.loads(p.read_text())
    d["pipeline"]["status"] = "retry_scheduled"
    p.write_text(json.dumps(d, indent=2))
    seen = []

    def tick(_s):
        seen.append(sorted(sent))
        _finish(runs, "arm2-7")
        if (runs / "arm2-12").exists():
            _finish(runs, "arm2-12")
    monkeypatch.setattr(cr.time, "sleep", tick)
    r.run()
    assert seen[0] == ["arm2-7"]  # 7 waits for its retry and the cap of 1 is full: 12 not submitted yet
    assert sorted(sent) == ["arm2-12", "arm2-7"]

"""Admin API (src_new/api/admin.py)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src_new.api import admin, security
from src_new.api.main import app


class FakeRedis:
    def __init__(self):
        self.kv, self.lists, self.sets, self.ttls = {}, {"validation.ui.celery": 3}, {}, {}

    def get(self, k):
        return self.kv.get(k)

    def incr(self, k):
        self.kv[k] = int(self.kv.get(k, 0)) + 1
        return self.kv[k]

    def expire(self, k, s):
        self.ttls[k] = s

    def ttl(self, k):
        return self.ttls.get(k, -1) if k in self.kv else -2

    def llen(self, k):
        return self.lists.get(k, 0)

    def delete(self, k):
        self.lists.pop(k, None)

    def lrange(self, k, a, b):
        n = self.lists.get(k, 0)
        return [json.dumps({"headers": {"id": rid}}).encode() for rid in (["busy", "done", "gone"] + ["x"] * n)[:n]]

    def sadd(self, k, v):
        self.sets.setdefault(k, set()).add(v)

    def srem(self, k, v):
        self.sets.get(k, set()).discard(v)

    def smembers(self, k):
        return {x.encode() for x in self.sets.get(k, set())}


@pytest.fixture
def env(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setenv("BAT3_RUNS_DIR", str(runs))
    monkeypatch.setenv("BAT3_ADMIN_PASSWORD", "correct horse")
    monkeypatch.setenv("BAT3_EXAMPLE_RUNS", '["example"]')
    r = FakeRedis()
    monkeypatch.setattr(security, "_redis", r)
    monkeypatch.setattr(admin, "_password_core", lambda: None)  # env password only
    monkeypatch.setattr(admin, "_stored", (0.0, None))
    admin._cache.clear()
    for rid, status in (("example", "success"), ("done", "success"), ("busy", "running")):
        (runs / rid).mkdir()
        (runs / rid / "results.json").write_text(json.dumps(
            {"created_at": "2026-11-10T10:00:00+00:00",
             "pipeline": {"status": status, "finished_at": "2026-11-10T10:05:00+00:00"}}))
    (runs / "example" / "render").mkdir()
    (runs / "example" / "render" / "system.png").write_bytes(b"png")
    return SimpleNamespace(runs=runs, redis=r)


@pytest.fixture
def client():
    return TestClient(app)


def token(client):
    r = client.post("/api/v1/admin/login", json={"password": "correct horse"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_login(env, client, monkeypatch):
    assert client.post("/api/v1/admin/login", json={"password": "nope"}).status_code == 401
    assert client.get("/api/v1/admin/overview").status_code == 401
    assert client.get("/api/v1/admin/overview", headers={"Authorization": "Bearer x.y"}).status_code == 401
    h = token(client)
    monkeypatch.setattr(admin, "_k8s", lambda: (_ for _ in ()).throw(RuntimeError("no cluster")))
    monkeypatch.setattr(admin, "_workers", lambda: {"workers": []})
    body = client.get("/api/v1/admin/overview", headers=h).json()
    assert body["queues"]["queues"][0] == {"name": "validation.ui.celery", "waiting": 3}
    assert body["runs"]["total"] == 3 and body["runs"]["by_status"]["running"] == 1
    assert "error" in body["deployments"]  # one failing section does not break the page


def test_admin_disabled_without_password(env, client, monkeypatch):
    monkeypatch.delenv("BAT3_ADMIN_PASSWORD")
    assert client.post("/api/v1/admin/login", json={"password": ""}).status_code == 503


def _login_from(client, ip, password):
    from src_new.api.routes import runs
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runs, "_requester_ip", lambda request: ip)
        return client.post("/api/v1/admin/login", json={"password": password})


def test_failed_logins_are_throttled_per_address(env, client):
    for _ in range(11):
        _login_from(client, "198.51.100.1", "nope")
    wrong = _login_from(client, "198.51.100.1", "nope")
    right = _login_from(client, "198.51.100.1", "correct horse")
    assert wrong.status_code == right.status_code == 429
    assert wrong.json() == right.json()  # the password is not checked
    key = admin._login_key("198.51.100.1")
    assert env.redis.ttls[key] == admin.LOGIN_WINDOW_S  # the bucket expires
    del env.redis.kv[key]  # expired
    assert _login_from(client, "198.51.100.1", "correct horse").status_code == 200


def test_other_clients_cannot_lock_the_admin_out(env, client):
    """GitHub #53: no IP-independent bucket gates the login."""
    for n in range(200):
        _login_from(client, f"203.0.113.{n % 20}", "nope")
    assert _login_from(client, "192.0.2.10", "correct horse").status_code == 200
    assert all(k.startswith("bioid:admin:fail:") and len(k) == len("bioid:admin:fail:") + 32
               for k in env.redis.kv)


def test_login_works_without_redis(env, client, monkeypatch):
    class Down:
        def __getattr__(self, name):
            raise ConnectionError("redis down")
    monkeypatch.setattr(security, "_redis", Down())
    assert _login_from(client, "198.51.100.1", "nope").status_code == 401
    assert _login_from(client, "198.51.100.1", "correct horse").status_code == 200


def test_password_change_invalidates_sessions(env, client, monkeypatch):
    h = token(client)
    monkeypatch.setenv("BAT3_ADMIN_PASSWORD", "new")
    assert client.post("/api/v1/admin/runs/done/retention", json={"retention": "preserve"},
                       headers=h).status_code == 401


class FakeSecrets:
    """The password Secret (CoreV1Api read/patch)."""
    def __init__(self, fail=None):
        self.data, self.fail, self.reads = {}, fail, 0

    def read_namespaced_secret(self, name, ns):
        assert name == admin.PASSWORD_SECRET
        self.reads += 1
        if self.fail:
            raise self.fail
        return SimpleNamespace(data=dict(self.data))

    def patch_namespaced_secret(self, name, ns, body):
        assert name == admin.PASSWORD_SECRET and set(body) == {"stringData"}
        import base64
        self.data = {k: base64.b64encode(v.encode()).decode() for k, v in body["stringData"].items()}


def test_password_change(env, client, monkeypatch):
    secrets = FakeSecrets()
    monkeypatch.setattr(admin, "_password_core", lambda: secrets)
    h = token(client)
    assert client.get("/api/v1/admin/password", headers=h).json()["source"] == "env"
    change = lambda cur, new, hh=h: client.post("/api/v1/admin/password", json={"current": cur, "new": new}, headers=hh)
    assert change("wrong", "a much longer one").status_code == 403  # keeps the session
    assert change("correct horse", "short").status_code == 422
    r = change("correct horse", "battery staple 42")
    assert r.status_code == 200
    assert "battery" not in str(secrets.data) and admin._stored[1].startswith("scrypt$")
    new_h = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/api/v1/admin/password", headers=h).status_code == 401  # every old session ends
    assert client.get("/api/v1/admin/password", headers=new_h).json()["source"] == "page"
    login = lambda pw: client.post("/api/v1/admin/login", json={"password": pw}).status_code
    assert login("correct horse") == 401  # the env password no longer works
    assert login("battery staple 42") == 200
    # another API process reads the hash from the Secret
    reads = secrets.reads
    monkeypatch.setattr(admin, "_stored", (0.0, None))
    assert login("battery staple 42") == 200 and secrets.reads == reads + 1
    # recovery: the hash removed from the Secret, the env password again
    secrets.data = {}
    monkeypatch.setattr(admin, "_stored", (0.0, None))
    assert login("correct horse") == 200


def test_unreadable_password_secret_never_revives_the_env_password(env, client, monkeypatch):
    secrets = FakeSecrets()
    monkeypatch.setattr(admin, "_password_core", lambda: secrets)
    h = token(client)
    assert client.post("/api/v1/admin/password", json={"current": "correct horse", "new": "battery staple 42"},
                       headers=h).status_code == 200
    secrets.fail = RuntimeError("API server down")
    monkeypatch.setattr(admin, "_stored", (time.time() - 60, admin._stored[1]))  # stale: re-read fails
    assert client.post("/api/v1/admin/login", json={"password": "correct horse"}).status_code == 401
    assert client.post("/api/v1/admin/login", json={"password": "battery staple 42"}).status_code == 200
    monkeypatch.setattr(admin, "_stored", (0.0, None))  # nothing known: refuse
    assert client.post("/api/v1/admin/login", json={"password": "correct horse"}).status_code == 503


def test_password_change_needs_the_secret(env, client, monkeypatch):
    secrets = FakeSecrets()
    secrets.patch_namespaced_secret = lambda *a: (_ for _ in ()).throw(type("E", (Exception,), {"status": 404})())
    monkeypatch.setattr(admin, "_password_core", lambda: secrets)
    h = token(client)
    r = client.post("/api/v1/admin/password", json={"current": "correct horse", "new": "battery staple 42"}, headers=h)
    assert r.status_code == 503 and admin.PASSWORD_SECRET in r.json()["detail"]
    assert client.post("/api/v1/admin/login", json={"password": "correct horse"}).status_code == 200


def test_run_actions(env, client):
    h = token(client)
    r = client.post("/api/v1/admin/runs/example/delete", headers=h)
    assert r.status_code == 403
    assert client.post("/api/v1/admin/runs/busy/delete", headers=h).status_code == 400
    r = client.post("/api/v1/admin/runs/done/retention", json={"retention": "preserve"}, headers=h)
    assert r.json()["retention"] == {"policy": "preserve"}
    assert client.post("/api/v1/admin/runs/done/delete", headers=h).status_code == 200
    assert (env.runs / "_expired" / "done" / "results.json").is_file()
    assert client.post("/api/v1/admin/expired/done/restore", headers=h).status_code == 200
    assert (env.runs / "done" / "results.json").is_file()
    assert client.post("/api/v1/admin/runs/%2e%2e/delete", headers=h).status_code in (404, 422)


def test_kubernetes_actions_are_limited(env, client, monkeypatch):
    calls = []
    apps = SimpleNamespace(
        patch_namespaced_deployment_scale=lambda n, ns, body: calls.append(("scale", n, body)),
        patch_namespaced_deployment=lambda n, ns, body: calls.append(("restart", n)))
    core = SimpleNamespace(delete_namespaced_pod=lambda n, ns: calls.append(("pod", n)))
    monkeypatch.setattr(admin, "_k8s", lambda: (apps, core))
    h = token(client)
    assert client.post("/api/v1/admin/deployments/bat3-ui-worker/scale", json={"replicas": 4}, headers=h).status_code == 200
    assert client.post("/api/v1/admin/deployments/bat3-ui-worker/scale", json={"replicas": 99}, headers=h).status_code == 422
    assert client.post("/api/v1/admin/deployments/bat3-ceitec-bat3-api/scale", json={"replicas": 2}, headers=h).status_code == 400
    for other in ("validation-api", "mdpc-dashboard", "pdbcharges-toolkit-2"):
        assert client.post(f"/api/v1/admin/deployments/{other}/restart", headers=h).status_code == 404
        assert client.post(f"/api/v1/admin/pods/{other}-abc/delete", headers=h).status_code == 404
    assert client.post("/api/v1/admin/deployments/bat3-redis/restart", headers=h).status_code == 400
    assert client.post("/api/v1/admin/pods/bat3-redis-x-y/delete", headers=h).status_code == 400
    assert client.post("/api/v1/admin/deployments/bioid-mcp/restart", headers=h).status_code == 200
    assert client.post("/api/v1/admin/pods/bat3-ui-worker-abc-123/delete", headers=h).status_code == 200
    assert calls == [("scale", "bat3-ui-worker", {"spec": {"replicas": 4}}), ("restart", "bioid-mcp"),
                     ("pod", "bat3-ui-worker-abc-123")]


def test_queue_actions(env, client, monkeypatch):
    sent = []
    fake_control = SimpleNamespace(cancel_consumer=lambda q: sent.append(("pause", q)),
                                   add_consumer=lambda q: sent.append(("resume", q)))
    monkeypatch.setattr("src_new.celery_app.celery.control", fake_control, raising=False)
    h = token(client)
    monkeypatch.setattr("src_new.results.results_manager.ResultsManager.finish_run",
                        lambda self, status: sent.append(("finish", self.path.parent.name, status)),
                        raising=False)
    env.redis.lists["validation.ui.celery"] = 3
    (env.runs / "busy" / "results.json").write_text(json.dumps({"pipeline": {"status": "queued"}}))
    out = client.post("/api/v1/admin/queues/validation.ui.celery/purge", headers=h).json()
    assert out["removed"] == 3 and out["cancelled"] == ["busy"]  # done: finished; gone: no run
    assert client.post("/api/v1/admin/queues/celery/pause", headers=h).status_code == 200
    assert client.post("/api/v1/admin/queues/celery/resume", headers=h).status_code == 200
    assert client.post("/api/v1/admin/queues/other/purge", headers=h).status_code == 404
    assert sent == [("finish", "busy", "cancelled"), ("pause", "celery"), ("resume", "celery")]


def test_admin_routes_not_published(client):
    assert not [p for p in client.get("/openapi.json").json()["paths"] if "admin" in p]


def test_limits_are_editable_with_per_address_exceptions(env, client, monkeypatch):
    from src_new.api import security as sec
    monkeypatch.setattr(sec, "_limits_cache", (0.0, None))
    h = token(client)
    r = client.put("/api/v1/admin/settings/limits", json={"submit_per_hour": 30, "queue_cap": 0}, headers=h)
    assert r.status_code == 200 and r.json()["submit_per_hour"] == 30 and r.json()["queue_cap"] == 0
    assert client.put("/api/v1/admin/settings/limits", json={"submit_per_hour": -1}, headers=h).status_code == 422
    r = client.put("/api/v1/admin/settings/limits/exceptions",
                   json={"address": "192.0.2.0/24", "label": "mdval campaign", "per_hour": 1000}, headers=h)
    assert r.json()["exceptions"] == {"192.0.2.0/24": {"label": "mdval campaign", "per_hour": 1000}}
    assert client.put("/api/v1/admin/settings/limits/exceptions",
                      json={"address": "not-an-ip", "per_hour": 5}, headers=h).status_code == 422
    assert sec.hourly_limit_for("192.0.2.77") == 1000
    assert sec.hourly_limit_for("198.51.100.1") == 30
    # stored on the runs volume, so it survives restarts (Redis has no persistence)
    assert json.loads((env.runs / "_settings" / "limits.json").read_text())["submit_per_hour"] == 30
    assert client.get("/api/v1/admin/overview", headers=h).json()["limits"]["exceptions"]
    r = client.delete("/api/v1/admin/settings/limits/exceptions",
                      params={"address": "192.0.2.0/24"}, headers=h)
    assert r.json()["exceptions"] == {}
    assert client.get("/api/v1/admin/settings/limits").status_code == 401


def test_identification_reports(env, client, monkeypatch):
    from src_new.api import reports
    data = {"pipeline": {"status": "success", "run_name": "Trypsin"}, "data": {"verification": {
        "seg_0_A": {"verified_hits": [{"database": "uniprot", "identifier": "P00760", "ident_type": "UNIPROT_ID",
                                       "name": "Cationic trypsin", "is_verified": True, "final_confidence": 91}]}}}}
    (env.runs / "done" / "results.json").write_text(json.dumps(data))
    r = client.post("/api/v1/runs/done/reports", json={"segment": "seg_0_A", "note": "this is chymotrypsin",
                                                       "suggestion": "P00766"})
    assert r.status_code == 201, r.text
    assert client.post("/api/v1/runs/done/reports", json={"segment": "nope"}).status_code == 404
    assert client.post("/api/v1/runs/missing/reports", json={"segment": "seg_0_A"}).status_code == 404
    assert client.get("/files/_reports/").status_code == 404  # never served

    assert client.get("/api/v1/admin/reports").status_code == 401
    h = token(client)
    listing = client.get("/api/v1/admin/reports", headers=h).json()
    assert listing["open"] == 1
    rep = listing["reports"][0]
    assert rep["answer"]["identifier"] == "P00760" and rep["answer"]["name"] == "Cationic trypsin"
    assert rep["suggestion"] == "P00766" and "reporter_hash" not in rep
    done = client.put(f"/api/v1/admin/reports/{rep['id']}", headers=h, json={"status": "resolved",
                                                                            "admin_note": "checked"}).json()
    assert done["status"] == "resolved"
    assert client.put(f"/api/v1/admin/reports/{rep['id']}", headers=h, json={"status": "bogus"}).status_code == 422
    assert client.put("/api/v1/admin/reports/../x", headers=h, json={}).status_code in (404, 405)

    monkeypatch.setattr(reports, "PER_HOUR", 1)
    assert client.post("/api/v1/runs/done/reports", json={"segment": "seg_0_A"}).status_code == 429


def test_blast_services_report_their_health(monkeypatch):
    """2026-11-19: the admin page shows each BLAST service's state and download."""
    from src_new.api import admin

    class Answer:
        def __init__(self, body):
            self.body = body

        def json(self):
            if isinstance(self.body, Exception):
                raise self.body
            return self.body

    def fake_get(url, timeout):
        if "uniref50" in url:
            raise ConnectionError("refused")
        return Answer({"db": "nr", "state": "staging", "release": None, "prefetch": "nr-20261022-010501",
                       "staging": {"done_bytes": 5, "total_bytes": 10, "files_done": 1, "files_total": 2},
                       "searches": 3, "error": ""})

    import requests
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(admin, "_k8s", lambda: (_ for _ in ()).throw(RuntimeError("no cluster")))
    rows = {r["db"]: r for r in admin._blast_services()}
    assert set(rows) == {"nr", "nt", "core_nt", "uniref50"}
    assert rows["nr"]["state"] == "staging" and rows["nr"]["staging"]["files_total"] == 2
    assert rows["nr"]["counts"]["searches"] == 3 and rows["nr"]["used_by_workers"] is False
    assert rows["uniref50"]["state"] == "no answer"


class _FakeK8s:
    """Deployments and claims of the BLAST services, as the admin API sees them."""

    def __init__(self):
        from types import SimpleNamespace as NS
        self.NS = NS
        self.replicas = {"bioid-blast-nr": 1}
        self.claims = {"bioid-blast-nr-nvme": "Bound"}
        self.env = [NS(name="BLAST_DB_PATH"), NS(name="BLAST_FETCH_SNAPSHOT"), NS(name="TZ")]
        self.patches = []

    def _404(self):
        exc = Exception("Not Found")
        exc.status = 404  # as kubernetes' ApiException
        return exc

    # apps
    def read_namespaced_deployment(self, name, ns):
        if name not in self.replicas:
            raise self._404()
        NS = self.NS
        return NS(spec=NS(replicas=self.replicas[name], template=NS(spec=NS(containers=[NS(env=self.env)]))))

    def patch_namespaced_deployment_scale(self, name, ns, body):
        self.replicas[name] = body["spec"]["replicas"]

    def patch_namespaced_deployment(self, name, ns, body):
        self.patches.append(body)

    # core
    def read_namespaced_persistent_volume_claim(self, name, ns):
        if name not in self.claims:
            raise self._404()
        NS = self.NS
        deleting = self.claims[name] == "deleting"
        return NS(metadata=NS(deletion_timestamp="now" if deleting else None), status=NS(phase=self.claims[name]))

    def delete_namespaced_persistent_volume_claim(self, name, ns):
        self.claims.pop(name, None)

    def create_namespaced_persistent_volume_claim(self, ns, body):
        assert body["spec"]["storageClassName"] == "zfs-csi"
        self.claims[body["metadata"]["name"]] = body["spec"]["resources"]["requests"]["storage"]


def test_nvme_copy_off_frees_the_volume_and_on_copies_from_nfs(monkeypatch):
    from fastapi.testclient import TestClient
    from src_new.api import admin
    from src_new.api.main import app
    k = _FakeK8s()
    monkeypatch.setattr(admin, "_k8s", lambda: (k, k))
    app.dependency_overrides[admin.require_admin] = lambda: None
    try:
        c = TestClient(app)
        assert admin._nvme_state(k, k, "bioid-blast-nr", "bioid-blast-nr-nvme", "900Gi")["on"] is True
        assert c.post("/api/v1/admin/blast/nr/nvme", json={"on": False}).json() == {"db": "nr", "on": False}
        assert k.replicas["bioid-blast-nr"] == 0 and "bioid-blast-nr-nvme" not in k.claims
        assert admin._nvme_state(k, k, "bioid-blast-nr", "bioid-blast-nr-nvme", "900Gi")["on"] is False
        assert c.post("/api/v1/admin/blast/nr/nvme", json={"on": True}).status_code == 200
        assert k.claims["bioid-blast-nr-nvme"] == "900Gi" and k.replicas["bioid-blast-nr"] == 1
        # never download on: the update's snapshot setting is removed
        assert k.patches == [[{"op": "remove", "path": "/spec/template/spec/containers/0/env/1"}]]
        k.claims["bioid-blast-nr-nvme"] = "deleting"
        assert c.post("/api/v1/admin/blast/nr/nvme", json={"on": True}).status_code == 409
        assert c.post("/api/v1/admin/blast/pdbaa/nvme", json={"on": True}).status_code == 404
        assert c.post("/api/v1/admin/blast/nr/nvme", json={"on": "yes"}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_stopped_blast_service_is_not_asked(monkeypatch):
    """2026-12-02: scaled to 0 = stopped (searches on NFS), no health request
    and no connection error; its volume is reported so it can be freed."""
    import requests
    from src_new.api import admin
    k = _FakeK8s()
    k.replicas["bioid-blast-nr"] = 0
    monkeypatch.setattr(admin, "_k8s", lambda: (k, k))
    asked = []
    monkeypatch.setattr(requests, "get", lambda url, timeout: asked.append(url) or (_ for _ in ()).throw(ConnectionError()))
    nr = {r["db"]: r for r in admin._blast_services()}["nr"]
    assert nr["state"] == "stopped" and nr["error"] == "" and nr["used_by_workers"] is False
    assert nr["nvme"] == {"on": False, "replicas": 0, "volume": "Bound", "claim": "bioid-blast-nr-nvme", "size": "900Gi"}
    assert not any("bioid-blast-nr" in u for u in asked)


def test_campaign_limits_set_on_the_admin_page(env, client, monkeypatch):
    # 2026-11-29: the campaign runner reads these every loop (scripts/campaign_rerun.py)
    from src_new import campaign_limits
    h = token(client)
    r = client.put("/api/v1/admin/lanes/repository/campaign", json={"max_waiting": 96}, headers=h)
    assert r.status_code == 200 and r.json()["limits"] == {"max_in_flight": 32, "max_waiting": 96}
    stored = json.loads((env.runs / "_settings" / "campaign_limits.json").read_text())
    assert stored == {"max_in_flight": 32, "max_waiting": 96}
    for bad in ({"max_waiting": -1}, {"max_in_flight": 0}, {"max_in_flight": "8"}, {"speed": 3}, {"max_waiting": True}):
        assert client.put("/api/v1/admin/lanes/repository/campaign", json=bad, headers=h).status_code == 400
    assert client.put("/api/v1/admin/lanes/repository/campaign", json={"max_waiting": 9}).status_code == 401
    assert campaign_limits.limits()["max_waiting"] == 96
    monkeypatch.setattr(admin, "_k8s", lambda: (_ for _ in ()).throw(RuntimeError("no cluster")))
    monkeypatch.setattr(admin, "_workers", lambda: {"workers": []})
    cards = {c["lane"]: c for c in client.get("/api/v1/admin/overview", headers=h).json()["lanes"]}
    assert cards["repository"]["campaign"]["limits"]["max_waiting"] == 96
    assert cards["web"]["campaign"] is None


def test_campaign_progress_from_the_runner_state(tmp_path):
    from src_new import campaign_limits
    d = tmp_path / "rerun-g2"
    d.mkdir()
    (d / "state.json").write_text(json.dumps({
        "1": {"status": "done:success"}, "2": {"status": "done:failed"}, "3": {"status": "submitted"},
        "4": {"status": "waiting_retry"}, "5": {"run_id": "g2-5"}, "6": {"status": "lost"}}))
    (tmp_path / "rerun-broken").mkdir()
    (tmp_path / "rerun-broken" / "state.json").write_text("{not json")
    (arm,) = campaign_limits.campaigns(tmp_path)
    assert arm["arm"] == "g2" and arm["done"] == 2 and arm["failed"] == 1
    assert (arm["submitted"], arm["waiting_retry"], arm["lost"]) == (1, 1, 1)

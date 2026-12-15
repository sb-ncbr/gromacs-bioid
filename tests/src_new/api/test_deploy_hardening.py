"""Deployment manifests: Kubernetes identities (#54) and NetworkPolicies (#55)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src_new.api import admin

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"


def _deployments():
    for path in sorted(DEPLOY.glob("*.yaml")):
        for doc in path.read_text().split("\n---"):
            if re.search(r"^kind: Deployment$", doc, re.M):
                yield path.name, re.search(r"^  name: (\S+)", doc, re.M).group(1), doc


@pytest.mark.parametrize("name,doc", [(n, d) for _, n, d in _deployments()])
def test_workloads_get_no_kubernetes_token(name, doc):
    assert "serviceAccountName: bioid-workload" in doc, name
    assert "automountServiceAccountToken: false" in doc, name


def test_api_role_covers_what_the_admin_page_touches():
    rbac = (DEPLOY / "bioid-rbac.yaml").read_text()
    names = set(re.findall(r"[a-z0-9][a-z0-9-]+", rbac))
    claims = set(admin.PVCS) | {row[3] for row in admin.BLAST_SERVICES}
    assert set(admin.DEPLOYMENTS) <= names
    assert claims <= names
    assert "default" not in re.findall(r"name: (\S+)", rbac)  # never the shared account
    # secrets: the admin password one only, by name
    rule = re.search(r'resources: \["secrets"\]\n\s+resourceNames: \[([^\]]*)\]', rbac)
    assert rule and rule.group(1).strip() == admin.PASSWORD_SECRET


def test_internal_services_have_ingress_policies():
    netpol = (DEPLOY / "bioid-netpol-internal.yaml").read_text()
    for app in ["bat3-redis", "bioid-cache-redis"] + [row[1] for row in admin.BLAST_SERVICES]:
        assert app in netpol, app


def test_public_services_admit_only_the_ingress_and_known_clients():
    netpol = (DEPLOY / "bioid-netpol-ingress.yaml").read_text()
    for app in ("bat3-ceitec-bat3-api", "bat3-ceitec-bat3-web", "bioid-mcp", "validation-docs"):
        assert app in netpol, app
    assert "kubernetes.io/metadata.name: kube-system" in netpol
    # the campaign runner submits to the repository queue in-cluster
    assert "bioid-campaign-rerun" in netpol


@pytest.mark.parametrize("name", ["bioid-netpol-internal.yaml", "bioid-netpol-ingress.yaml"])
def test_policies_select_bioid_pods_only(name):
    netpol = (DEPLOY / name).read_text()
    assert "podSelector: {}" not in netpol  # never the whole shared namespace

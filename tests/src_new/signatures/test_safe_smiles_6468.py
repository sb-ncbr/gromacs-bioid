"""Database SMILES that RDKit never finishes cannot stall a run (issue 6468,
journal/polish2/issue_6468_memory.md): RDKit 2026.09.2 grows without bound on
the cyclodextrin cage PubChem CID 156616318 during sanitization."""
from __future__ import annotations

import subprocess

import pytest

from src_new.signatures import safe_smiles
from src_new.signatures.skeletize import from_smiles

# PubChem CID 156616318 (27 independent rings, 286 heavy atoms)
CAGE = "C([C@@H]1[C@@H]2[C@@H]([C@H]([C@H](O1)O[C@@H]3[C@H](O[C@@H]([C@@H]([C@H]3O)O)O[C@@H]4[C@H](O[C@@H]([C@@H]([C@H]4O)O)O[C@@H]5[C@H](O[C@@H]([C@@H]([C@H]5O)O)O[C@@H]6[C@H](O[C@@H]([C@@H]([C@H]6O)O)O[C@@H]7[C@H](O[C@@H]([C@@H]([C@H]7O)O)O[C@@H]8[C@H](O[C@@H]([C@@H]([C@H]8O)O)O[C@@H]9[C@H](O[C@@H]([C@@H]([C@H]9O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@@H]([C@@H]([C@H]1O)O)O[C@@H]1[C@H](O[C@H](O2)[C@@H]([C@H]1O)O)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)CO)O)O)O"
GAMMA_CD = ("OC[C@H]1O[C@@H]2O[C@H]3[C@H](O)[C@@H](O)[C@@H](O[C@H]4[C@H](O)[C@@H](O)[C@@H](O[C@H]5"
            "[C@H](O)[C@@H](O)[C@@H](O[C@H]6[C@H](O)[C@@H](O)[C@@H](O[C@H]7[C@H](O)[C@@H](O)[C@@H]"
            "(O[C@H]8[C@H](O)[C@@H](O)[C@@H](O[C@H]9[C@H](O)[C@@H](O)[C@@H](O[C@H]1[C@H](O)[C@H]2O)"
            "O[C@@H]9CO)O[C@@H]8CO)O[C@@H]7CO)O[C@@H]6CO)O[C@@H]5CO)O[C@@H]4CO)O[C@@H]3CO")


@pytest.fixture(autouse=True)
def _fresh_verdicts():
    safe_smiles._verdicts.clear()
    yield
    safe_smiles._verdicts.clear()


def _no_probe(*a, **k):
    raise AssertionError("molecules with few rings must not be probed")


def test_ordinary_molecules_parse_directly(monkeypatch):
    monkeypatch.setattr(safe_smiles, "run_subprocess", _no_probe)
    for smi in ("CCO", "c1ccccc1O", GAMMA_CD):
        assert from_smiles(smi) is not None
    assert from_smiles("not a smiles") is None


def test_cage_counts_as_risky():
    from rdkit import Chem
    assert safe_smiles.ring_count(Chem.MolFromSmiles(CAGE, sanitize=False)) == 27
    assert safe_smiles.ring_count(Chem.MolFromSmiles(GAMMA_CD, sanitize=False)) == 9


def test_cage_that_parses_in_time_is_kept():
    mol = safe_smiles.mol_from_smiles(CAGE)
    assert mol is not None and mol.GetNumHeavyAtoms() == 286
    assert safe_smiles._verdicts[CAGE] is True


def test_cage_that_does_not_finish_is_dropped_once(monkeypatch):
    calls = []

    def stalled(cmd, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(safe_smiles, "run_subprocess", stalled)
    assert from_smiles(CAGE) is None
    assert from_smiles(CAGE) is None
    assert len(calls) == 1  # the verdict is remembered


def test_probe_is_killed_at_its_time_limit(monkeypatch):
    monkeypatch.setattr(safe_smiles, "_PROBE", "import time\ntime.sleep(30)\n")
    monkeypatch.setattr(safe_smiles, "PROBE_TIMEOUT_S", 1.0)
    assert safe_smiles.mol_from_smiles(CAGE) is None

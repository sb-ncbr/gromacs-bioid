"""Signature canonicalisation, generator order, stage budget and expected outcomes.

- inchi_key_standardized: the neutralised canonical tautomer's InChIKey
- bond-order perception generators run last; signatures keep registry order
- verify_results budget 3600 s
- expected outcomes are not warnings (lipid_shorthand None, rejected queries,
   SELFIES constraint failures, the legacy residue-graph FASTA walk)
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from rdkit import Chem

from src_new.config.loader import SignaturesConfig
from src_new.pipeline_steps import (
    _generation_order, _in_registry_order, _record_resolver_errors, _stage_budget_seconds)
from src_new.signatures.canonical import CANONICAL_SIGNATURE_TYPES
from src_new.signatures.generators.inchi import standardized_inchikey
from src_new.signatures.registry import get_default_generators


# -- standardized InChIKey ---------------------------------------------------------------------

def test_enolate_perception_becomes_the_acetyl_amide():
    # C=C([O-])N... perceived for CC(=O)N... (PubChem 146018721)
    enolate = Chem.MolFromSmiles("C=C([O-])N1CCC(C(=O)N(C)C(C)C)CC1")
    amide = Chem.MolFromSmiles("CC(=O)N1CCC(C(=O)N(C)C(C)C)CC1")
    assert standardized_inchikey(enolate) == Chem.MolToInchiKey(amide)


def test_a_standard_molecule_has_no_second_key():
    for smi in ("CC(=O)Oc1ccccc1C(=O)O", "CCO", "c1ccccc1"):
        assert standardized_inchikey(Chem.MolFromSmiles(smi)) is None


def test_carboxylate_is_neutralised():
    acetate = Chem.MolFromSmiles("CC(=O)[O-]")
    assert standardized_inchikey(acetate) == Chem.MolToInchiKey(Chem.MolFromSmiles("CC(=O)O"))


def test_wired_as_an_inchikey_signature_after_inchi_key():
    names = [g.name for g in get_default_generators(SignaturesConfig())]
    assert names.index("inchi_key_standardized") == names.index("inchi_key") + 1
    assert CANONICAL_SIGNATURE_TYPES["inchi_key_standardized"] == "inchikey"
    gen = next(g for g in get_default_generators(SignaturesConfig()) if g.name == "inchi_key_standardized")
    assert gen.signature_type == "inchikey"


def test_can_be_switched_off():
    names = [g.name for g in get_default_generators(SignaturesConfig(inchi_key_standardized=False))]
    assert "inchi_key_standardized" not in names


# -- generator order ---------------------------------------------------------------------

PERCEPTION = {"smiles", "smiles_not_sanitized", "inchi_key", "inchi_key_standardized", "selfies"}


def test_perception_generators_run_last_in_registry_order():
    gens = get_default_generators(SignaturesConfig())
    order = [g.name for g in _generation_order(gens)]
    tail = order[-len([g for g in gens if g.name in PERCEPTION]):]
    assert set(tail) <= PERCEPTION
    assert tail == [g.name for g in gens if g.name in PERCEPTION]
    assert order.index("skeleton_fp") < order.index("smiles")
    assert order.index("molecular_formula") < order.index("smiles")
    assert sorted(order) == sorted(g.name for g in gens)


def test_signatures_are_stored_in_registry_order():
    gens = get_default_generators(SignaturesConfig())
    produced = {"molecular_formula": "C2H6O", "skeleton_fp": "ab", "fasta_map_protein[B]": "GG",
                "fasta_map_protein[A]": "AA", "smiles": "CCO", "inchi_key": "LFQ..."}
    stored = list(_in_registry_order(produced, gens))
    assert stored == ["smiles", "inchi_key", "molecular_formula", "skeleton_fp",
                      "fasta_map_protein[B]", "fasta_map_protein[A]"]


# -- verify budget ---------------------------------------------------------------------

def test_verify_results_budget(monkeypatch):
    monkeypatch.setenv("VALIDATION_STAGE_BUDGETS", '{"identify_molecules": 4500}')
    assert _stage_budget_seconds("verify_results") == 3600
    assert _stage_budget_seconds("identify_molecules") == 4500
    assert _stage_budget_seconds("generate_signatures") == 1200


# -- expected outcomes --------------------------------------------------------------------

class _Results:
    def __init__(self):
        self.data = {}

    def get_data(self, path):
        return self.data.get(path)

    def set_data(self, path, value):
        self.data[path] = value


class _Ctx:
    def __init__(self):
        self.results = _Results()
        self.warnings = []

    def add_warning(self, code, message, details=None):
        self.warnings.append((code, message))


@pytest.mark.parametrize("message", [
    "[Identifier] PUBCHEM API identity search failed: HTTP 400 PUGREST.BadRequest The given listkey is invalid",
    "[Identifier] CHEMBL searching failed (client and REST API): HTTP 500: "
    '{"error_message": "Problem standardizing the query molecule"}',
])
def test_rejected_queries_are_not_warnings(message):
    ctx = _Ctx()
    _record_resolver_errors(ctx, "S", [{"resolver": "pubchem_struct", "generator": "smiles", "error": message}])
    assert ctx.warnings == []
    assert ctx.results.data["identification/_meta/not_applicable/S"][0]["resolver"] == "pubchem_struct"


def test_outages_are_still_warnings():
    ctx = _Ctx()
    _record_resolver_errors(ctx, "S", [{"resolver": "uniprot", "generator": "fasta_map_protein",
                                         "error": "HTTP 503 Service Unavailable"}])
    assert [c for c, _ in ctx.warnings] == ["identifier_resolver_failed"]


def test_selfies_constraint_failure_is_none(monkeypatch):
    import selfies
    from src_new.signatures.generators import selfies as gen_mod

    def boom(_smiles, *a, **k):
        raise selfies.EncoderError("input violates the currently-set semantic constraints")

    monkeypatch.setattr(gen_mod.selfies, "encoder", boom)
    gen = gen_mod.SelfiesGenerator(SignaturesConfig())
    mol = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    monkeypatch.setattr(gen_mod, "build_once_cached", lambda *a, **k: Chem.Mol(mol))
    monkeypatch.setattr(gen_mod, "assign_stereo_from_3d", lambda *a, **k: None)
    assert gen._generate(SimpleNamespace(molecule_type=None), None, None) is None


def test_legacy_fasta_walk_keyerror_is_none(monkeypatch):
    from src_new.signatures.generators import fasta

    def walk(*a, **k):
        raise KeyError(0)

    monkeypatch.setattr(fasta, "fragment_to_protseq_map_based_chains", walk)
    gen = fasta.MapFastaGeneratorProtein(SignaturesConfig())
    assert gen._generate(None, None, None) is None

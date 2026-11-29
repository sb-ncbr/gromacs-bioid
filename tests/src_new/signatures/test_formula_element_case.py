"""Capital element symbols (2026-11-29, g2 entries 2071-2119): an ion typed CL
or ZN gave a formula PubChem rejects with HTTP 500, which counted as an
outage and left the run incomplete. A single atom gets its standard case; a
molecule keeps its raw symbols (AMBER NA is an aromatic N, not sodium), and
the formula resolvers skip what is not element notation."""
from __future__ import annotations

import types

from src_new.config.loader import SignaturesConfig
from src_new.identification.resolvers.formula import is_element_formula
from src_new.molecules.instances import MoleculeInstance, MoleculeType
from src_new.signatures.generators.formula import (
    MolecularFormulaGenerator, MolecularFormulaHeavyGenerator)


def _frag(elements):
    return types.SimpleNamespace(atoms=types.SimpleNamespace(elements=list(elements)))


def test_a_capital_ion_gets_its_standard_symbol():
    gen = MolecularFormulaGenerator(SignaturesConfig())
    for raw, want in (("CL", "Cl"), ("ZN", "Zn"), ("NA", "Na"), ("MG", "Mg"), ("K", "K")):
        inst = MoleculeInstance(instance_id="t", molecule_type=MoleculeType.ION,
                                element_composition={raw: 1})
        assert gen._generate(inst, _frag([]), None) == want
    heavy = MolecularFormulaHeavyGenerator(SignaturesConfig())
    assert heavy._generate(None, _frag(["CL"]), None) == "Cl"


def test_a_molecule_keeps_its_raw_symbols():
    # M03 (test_topology_structure_w31): AMBER type NA must not become sodium
    gen = MolecularFormulaGenerator(SignaturesConfig())
    inst = MoleculeInstance(instance_id="t", element_composition={"C": 2, "NA": 1, "O": 1})
    assert "Na" not in gen._generate(inst, _frag([]), None)


def test_formula_resolvers_skip_leaked_atom_types():
    for good in ("C6H12O6", "Cl", "Zn", "C2H5Br2N", "H2O", "D2O", "CCl2O"):
        assert is_element_formula(good), good
    for bad in ("CL", "ZN", "C4124H6151N1021NA42O1206S38", "MG", "", None, "c6h6"):
        assert not is_element_formula(bad), bad

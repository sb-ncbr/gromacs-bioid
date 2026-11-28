"""Known answers (trypsin + benzamidine, 3PTB): a crystal ligand without
hydrogens stayed an all-single skeleton (RDKit needs the hydrogens to
determine bond orders), so its InChIKey and SMILES described the saturated
ring, cyclohexylmethanediamine, which then outranked benzamidine. Bond orders
now come from the CCD component of the residue name when the heavy-atom
graphs match."""
import io

import pytest

pytest.importorskip("MDAnalysis")
pytest.importorskip("rdkit")

import MDAnalysis as mda
from rdkit import Chem
from rdkit.Chem import AllChem

from src_new.signatures.generators import _perceive_cache as pc
from src_new.signatures.generators.smiles import _build_smiles_mol

BENZAMIDINE = "NC(=N)c1ccccc1"
BENZAMIDINE_KEY = "PXXJHWLDUBFPOL-UHFFFAOYSA-N"
SATURATED_KEY = "OYOFUEDXAMRQBB-UHFFFAOYSA-N"


def _heavy_atom_pdb(smiles: str, resname: str) -> mda.Universe:
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    AllChem.EmbedMolecule(mol, randomSeed=7)
    conf = mol.GetConformer()
    lines = []
    for a in mol.GetAtoms():
        if a.GetAtomicNum() == 1:
            continue  # a crystal structure: no hydrogens
        p = conf.GetAtomPosition(a.GetIdx())
        el = a.GetSymbol()
        name = f"{el}{len(lines) + 1}"
        lines.append(f"HETATM{len(lines) + 1:5d} {name:<4} {resname:>3} A   1    "
                     f"{p.x:8.3f}{p.y:8.3f}{p.z:8.3f}  1.00  0.00          {el:>2}")
    u = mda.Universe(io.StringIO("\n".join(lines) + "\nEND\n"), format="PDB")
    u.atoms.guess_bonds()
    return u


@pytest.fixture(autouse=True)
def _ccd(monkeypatch):
    monkeypatch.setattr(pc, "ccd_template_smiles",
                        lambda resname: {"BEN": BENZAMIDINE}.get(resname))
    pc.clear_cache()


def _keys(u):
    frag = u.atoms
    family = pc.build_once_family_mol(frag)
    smiles_mol = _build_smiles_mol(frag)
    return (Chem.MolToInchiKey(Chem.RemoveHs(family, sanitize=False)),
            Chem.MolToSmiles(Chem.RemoveHs(smiles_mol, sanitize=False)))


def test_benzamidine_without_hydrogens_gets_its_ccd_bond_orders():
    key, smiles = _keys(_heavy_atom_pdb(BENZAMIDINE, "BEN"))
    assert key == BENZAMIDINE_KEY
    assert Chem.MolToSmiles(Chem.MolFromSmiles(smiles)) == Chem.MolToSmiles(Chem.MolFromSmiles(BENZAMIDINE))


def _without_templates(u, monkeypatch):
    monkeypatch.setattr(pc, "ccd_template_smiles", lambda resname: None)
    pc.clear_cache()
    return _keys(u)


def test_unknown_residue_name_is_unchanged(monkeypatch):
    u = _heavy_atom_pdb(BENZAMIDINE, "XYZ")
    now = _keys(u)
    assert now == _without_templates(u, monkeypatch)
    assert now[0] != BENZAMIDINE_KEY


def test_a_different_graph_under_a_ccd_name_is_unchanged(monkeypatch):
    # p-toluidine named BEN: 8 heavy atoms, not benzamidine's graph
    u = _heavy_atom_pdb("CC1=CC=C(C=C1)N", "BEN")
    now = _keys(u)
    assert now == _without_templates(u, monkeypatch)

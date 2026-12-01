"""Unit tests for skeleton fingerprints (F12 contract). No network."""
from rdkit import Chem

import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))
from src_new.signatures.skeletize import (
    format_signature,
    fp_to_hex,
    from_smiles,
    heavy_formula,
    hex_to_fp,
    parse_signature,
    skeleton_fp,
    tanimoto,
    tanimoto_hex,
)


def test_bond_order_collapse_makes_aromatic_equal_aliphatic():
    benzene = from_smiles("c1ccccc1")
    cyclohexane = from_smiles("C1CCCCC1")
    assert tanimoto(skeleton_fp(benzene), skeleton_fp(cyclohexane)) == 1.0


def test_protonation_insensitive():
    acetic = from_smiles("CC(=O)O")
    acetate = from_smiles("CC(=O)[O-]")
    assert tanimoto(skeleton_fp(acetic), skeleton_fp(acetate)) == 1.0


def test_distinct_molecules_score_low():
    toluene = from_smiles("Cc1ccccc1")
    aniline_vs_phenol = from_smiles("Oc1ccccc1")
    sim = tanimoto(skeleton_fp(toluene), skeleton_fp(aniline_vs_phenol))
    assert sim < 0.9
    glycerol = from_smiles("OCC(O)CO")
    sim2 = tanimoto(skeleton_fp(toluene), skeleton_fp(glycerol))
    assert sim2 < 0.4


def test_heavy_formula_excludes_hydrogen():
    mol = from_smiles("CC(=O)O")  # C2H4O2
    assert heavy_formula(Chem.RemoveHs(Chem.Mol(mol), sanitize=False)) == "C2O2"
    azilsartan_like = from_smiles("c1ccc(cc1)c2nnn[nH]2")
    hf = heavy_formula(Chem.RemoveHs(Chem.Mol(azilsartan_like), sanitize=False))
    assert hf.startswith("C") and "H" not in hf


def test_format_parse_roundtrip():
    val = format_signature(from_smiles("Cc1ccccc1"))
    assert val is not None and val.startswith("skelfp:v1:")
    hex_part, heavy = parse_signature(val)
    assert hex_part and heavy == "C7"
    fp = hex_to_fp(hex_part)
    assert fp is not None
    assert tanimoto_hex(val, val) == 1.0


def test_parse_rejects_foreign_format():
    assert parse_signature("smiles:abc") == (None, "")


def test_robustness_on_none():
    assert skeleton_fp(None) is None
    assert heavy_formula(None) == ""
    assert from_smiles("") is None
    assert tanimoto_hex("", "") == 0.0


# 2026-12-01: metal-ligand bonds are broken by the standard rules
# (rdMolStandardize.MetalDisconnector) before the skeleton is taken, so an MD
# structure with distance-inferred metal bonds compares with database records
# that draw the metal as a separate ion.
HEME_MD = ("[CH2][CH][C]1[C](C)[C]2[CH][C]3[C](C)[C](CC[C]([O])[O])[C]4[CH][C]5[C](CC[C]([O])[O])"
           "[C](C)[C]6[CH][C]7[C]([CH][CH2])[C](C)[C]8[CH][C]1[N]2[Fe@SP3]([N]87)([N]34)[N]65")
HEME_PUBCHEM = ("CC1=C(CCC(=O)O)C2=CC3=C(C)C(C=C)=C([N-]3)C=C3C(C)=C(C=C)C(=N3)C=C3C(C)="
                "C(CCC(=O)O)C(=N3)C=C1[N-]2.[Fe+2]")


def _md(smiles):
    from rdkit import Chem
    m = Chem.MolFromSmiles(smiles, sanitize=False)
    m.UpdatePropertyCache(strict=False)
    return m


def test_heme_with_inferred_fe_n_bonds_matches_the_ionic_record():
    from src_new.signatures.skeletize import from_smiles, skeleton_fp, tanimoto
    assert tanimoto(skeleton_fp(_md(HEME_MD)), skeleton_fp(from_smiles(HEME_PUBCHEM))) == 1.0


def test_a_molecule_without_computed_valences_is_disconnected_too():
    """The generator's molecule (unsanitized, no property cache) made the
    disconnector raise "Pre-condition Violation" and the old skeleton was
    used (first live rerun of the heme, 2026-12-01)."""
    from rdkit import Chem
    from src_new.signatures.skeletize import from_smiles, skeleton_fp, tanimoto
    raw = Chem.MolFromSmiles(HEME_MD, sanitize=False)  # no UpdatePropertyCache
    assert tanimoto(skeleton_fp(raw), skeleton_fp(from_smiles(HEME_PUBCHEM))) == 1.0


def test_metal_chelates_compare_with_their_ionic_drawings():
    from src_new.signatures.skeletize import from_smiles, skeleton_fp, tanimoto
    pairs = [
        ("Nc1ncnc2c1ncn2C1OC(COP(=O)(O)OP(=O)(O)OP(=O)(O)O[Mg])C(O)C1O",
         "Nc1ncnc2c1ncn2C1OC(COP(=O)(O)OP(=O)(O)OP(=O)(O)O)C(O)C1O.[Mg+2]"),
        ("[cH-]1cccc1.[cH-]1cccc1.[Fe+2]", "C1=CC=C[CH]1[Fe][CH]1C=CC=C1"),
    ]
    for a, b in pairs:
        assert tanimoto(skeleton_fp(from_smiles(a)), skeleton_fp(from_smiles(b))) == 1.0


def test_molecules_without_a_metal_fingerprint_as_before():
    """No metal (metalloids included): the same bits as without disconnection."""
    from rdkit.Chem import AllChem
    from src_new.signatures.skeletize import (SKELFP_BITS, SKELFP_RADIUS, from_smiles,
                                              skeleton_fp, skeletize_mol)
    for smi in ("CC(=O)Oc1ccccc1C(=O)O", "OB(O)c1ccccc1", "C[Si](C)(C)O[Si](C)(C)C",
                "C[Se]CCC(N)C(=O)O", "C[As+](C)(C)CC(=O)[O-]", "C[Ge](C)(C)C"):
        m = from_smiles(smi)
        plain = AllChem.GetMorganFingerprintAsBitVect(skeletize_mol(m), SKELFP_RADIUS, nBits=SKELFP_BITS)
        assert skeleton_fp(m) == plain, smi

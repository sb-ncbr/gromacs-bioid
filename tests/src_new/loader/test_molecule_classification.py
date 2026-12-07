"""Segment molecule-type classification (v3.140, V-36).

Regression wave: run a5b785cc/b4813beb (PE_CL membrane) typed TOCL2 and POPE
as `unknown` and TIP3 water as `small_molecule`. Root causes:
 (a) nested-if blind spot: C>10,O>4 molecules with C/O outside (1,3) matched
     the outer branch and fell through every verdict (phospholipids and
     cardiolipins have C/O ~ 4.5-5);
 (b) water detection hard-coded three resnames ("SOL","HOH","WAT") while real
     force fields use TIP3/SPC/OPC families.
Grounding values (tests/data/gromacs_tpr_only probe): TOCL2 C81/O17/P2,
POPE C39/O8/P1/N1, TIP3 fragment = 1O+2H.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

mda = pytest.importorskip("MDAnalysis")

from src_new.config.loader import RunConfig
from src_new.input.discovery import inspect_directory, select_best_file_combination
from src_new.loader.fragment_store import FragmentStore
from src_new.loader.repair import TopologyRepair
from src_new.loader.strategies import load_simulation
from src_new.loader.universe_facade import LoadedUniverse
from src_new.molecules.instances import MoleculeType
from src_new.results.results_manager import ResultsManager

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
TPR_ONLY_DIR = DATA_DIR / "gromacs_tpr_only"


def _props(**kw):
    base = {"flags": {}, "atom_count_fragment": 10}
    base.update(kw)
    return types.SimpleNamespace(**base)


def _fragment(resnames, elements):
    return types.SimpleNamespace(
        residues=types.SimpleNamespace(resnames=resnames),
        atoms=types.SimpleNamespace(elements=elements),
    )


class TestClassificationDecisionList:
    """Direct _classify_molecule_type cases (no MDAnalysis needed)."""

    def _cls(self, **kw):
        return LoadedUniverse._classify_molecule_type(kw["props"], kw["frag"])

    def test_protein_flag_wins(self):
        assert self._cls(props=_props(flags={"is_protein": True}),
                         frag=_fragment(["ALA"], ["C"] * 10)) == MoleculeType.PROTEIN

    def test_nucleic_flag_wins_over_composition(self):
        # wave-7 guard: DNA C/O ~2.4 must not hit the lipid band
        assert self._cls(props=_props(flags={"is_nucleic": True}, atom_count_fragment=100),
                         frag=_fragment(["DT"], ["C"] * 50 + ["O"] * 20)) == MoleculeType.NUCLEIC

    def test_monoatomic_is_ion(self):
        assert self._cls(props=_props(atom_count_fragment=1),
                         frag=_fragment(["SOD"], ["Na"])) == MoleculeType.ION

    def test_cardiolipin_tocl2_is_lipid_via_resname(self):
        assert self._cls(props=_props(atom_count_fragment=248),
                         frag=_fragment(["TOCL2"], ["C"] * 81 + ["O"] * 17 + ["P"] * 2)) == MoleculeType.LIPID

    def test_pope_is_lipid_via_resname(self):
        assert self._cls(props=_props(atom_count_fragment=125),
                         frag=_fragment(["POPE"], ["C"] * 39 + ["O"] * 8 + ["P"] * 1)) == MoleculeType.LIPID

    def test_tip3_water_via_resname(self):
        assert self._cls(props=_props(atom_count_fragment=3),
                         frag=_fragment(["TIP3"], ["O", "H", "H"])) == MoleculeType.WATER

    def test_exotic_water_name_structural_fallback(self):
        # unknown resname, but 1O+2H => water (covers OP3 etc. not in the table)
        assert self._cls(props=_props(atom_count_fragment=3),
                         frag=_fragment(["XYZ"], ["O", "H", "H"])) == MoleculeType.WATER

    def test_legacy_glycerol_band_still_lipid(self):
        # glycerol-like C/O ~2.5 within legacy band (no resname knowledge)
        assert self._cls(props=_props(atom_count_fragment=40),
                         frag=_fragment(["LIG"], ["C"] * 25 + ["O"] * 10)) == MoleculeType.LIPID

    def test_glycan_polymer_is_carbohydrate_not_lipid(self):
        # wave-2 item 8a: 1FC1-class glycan polymer (NAG/BMA/MAN/FUC) —
        # C/O ~1 lands in the O-rich lipid band; the resname table must
        # claim CARBOHYDRATE first
        resnames = ["NAG", "NAG", "BMA", "MAN", "MAN", "FUC"]
        elements = ["C"] * 60 + ["O"] * 30 + ["N"] * 2
        assert self._cls(props=_props(atom_count_fragment=92),
                         frag=_fragment(resnames, elements)) == MoleculeType.CARBOHYDRATE

    def test_below_half_glycan_names_not_carbohydrate(self):
        # only 1 of 4 residues is a glycan name -> not a glycan segment
        resnames = ["NAG", "LIG", "LIG", "LIG"]
        elements = ["C"] * 8
        assert self._cls(props=_props(atom_count_fragment=8),
                         frag=_fragment(resnames, elements)) == MoleculeType.SMALL_MOLECULE

    def test_glycam_and_ccd_codes_typed(self):
        # GLYCAM codes only (0GA/4GB/0YB) and mixed CCD (BMA/SIA)
        assert self._cls(props=_props(atom_count_fragment=60),
                         frag=_fragment(["0GA", "4GB", "0YB"], ["C"] * 30 + ["O"] * 15)) \
            == MoleculeType.CARBOHYDRATE
        assert self._cls(props=_props(atom_count_fragment=60),
                         frag=_fragment(["BMA", "SIA", "NAG"], ["C"] * 30 + ["O"] * 15)) \
            == MoleculeType.CARBOHYDRATE

    def test_exactly_half_glycan_is_carbohydrate(self):
        # >= 50% threshold is inclusive
        resnames = ["NAG", "UNK"]
        elements = ["C"] * 10
        assert self._cls(props=_props(atom_count_fragment=10),
                         frag=_fragment(resnames, elements)) == MoleculeType.CARBOHYDRATE

    def test_phospholipid_band_covers_out_of_legacy_range(self):
        # unknown phospholipid resname: C/O 5 with P => lipid via P-band
        assert self._cls(props=_props(atom_count_fragment=100),
                         frag=_fragment(["XYZL"], ["C"] * 40 + ["O"] * 8 + ["P"] * 1)) == MoleculeType.LIPID

    def test_p_bearing_molecule_never_carbohydrate(self):
        # TOCL2-shape composition WITHOUT resname knowledge was historically
        # misclassifiable into the sugar band: P must exclude carbohydrate.
        assert self._cls(props=_props(atom_count_fragment=248),
                         frag=_fragment(["XYZC"], ["C"] * 81 + ["O"] * 17 + ["P"] * 2)) == MoleculeType.LIPID

    def test_o_rich_non_lipid_keeps_legacy_band_verdict(self):
        # Parity/documentation case: an O-rich mid-size molecule (sugar-like
        # C22O10) hits the legacy 1<C/O<3 band and yields LIPID. That verdict
        # predates v3.140 (the nested-if bug left it standing); we preserve it
        # rather than invent new sugar typing from the same broken band.
        assert self._cls(props=_props(atom_count_fragment=32),
                         frag=_fragment(["SUG"], ["C"] * 22 + ["O"] * 10)) == MoleculeType.LIPID

    def test_cyclodextrin_is_small_molecule_not_lipid(self):
        # deposit 6468: one RCD residue, gamma-cyclodextrin C48H80O40 (C/O 1.2)
        assert self._cls(props=_props(atom_count_fragment=168),
                         frag=_fragment(["RCD"], ["C"] * 48 + ["H"] * 80 + ["O"] * 40)) \
            == MoleculeType.SMALL_MOLECULE

    def test_disaccharide_is_small_molecule_not_lipid(self):
        # sucrose C12H22O11 (C/O 1.09) with an unknown residue name
        assert self._cls(props=_props(atom_count_fragment=45),
                         frag=_fragment(["SUC"], ["C"] * 12 + ["H"] * 22 + ["O"] * 11)) \
            == MoleculeType.SMALL_MOLECULE

    def test_o_rich_phosphorylated_molecule_keeps_lipid_band(self):
        # phosphorus keeps the legacy verdict even at C/O <= 1.5
        assert self._cls(props=_props(atom_count_fragment=40),
                         frag=_fragment(["XYZP"], ["C"] * 12 + ["O"] * 10 + ["P"])) \
            == MoleculeType.LIPID

    def test_small_molecule_default(self):
        assert self._cls(props=_props(atom_count_fragment=5),
                         frag=_fragment(["MN2"], ["C", "N"])) == MoleculeType.SMALL_MOLECULE

    def test_mid_range_without_p_is_not_lipid(self):
        # C/O 4.5 without P and without lipid resname => small molecule
        # (P-band intentionally guarded; factual UNKNOWN beats invented lipid)
        assert self._cls(props=_props(atom_count_fragment=54),
                         frag=_fragment(["XYZ"], ["C"] * 45 + ["O"] * 10)) == MoleculeType.SMALL_MOLECULE


class TestRealFixtureTypes:
    """End-to-end on the committed PE_CL tpr (run a5b785cc specimen)."""

    def test_pe_cl_types_after_load_and_repair(self, tmp_path: Path):
        cfg = RunConfig()
        bundle = inspect_directory(TPR_ONLY_DIR)
        dec = select_best_file_combination(bundle)
        res = ResultsManager(tmp_path / "r.json")
        lr = load_simulation(dec, bundle, cfg, res)
        rep = TopologyRepair(lr.universe, cfg).run()
        facade = LoadedUniverse(
            universe=lr.universe, decision=dec, repair_report=rep, results=res,
            enhanced_nucleic_recognition=cfg.signatures.enhanced_nucleic_acid_recognition,
        )
        store = FragmentStore(facade, res)
        types = {i.segment_ids[0]: i.molecule_type for i in store.get_all_instances()}
        assert types["seg_0_TOCL2"] == MoleculeType.LIPID
        assert types["seg_1_POPE"] == MoleculeType.LIPID
        assert types["seg_2_TIP3"] == MoleculeType.WATER
        assert types["seg_3_SOD"] == MoleculeType.ION


class TestTruncatedCharmmGlycans:
    """2026-11-29 (g2 audit): CHARMM glycan names cut to 3 characters by the
    PDB writer (MDposit 2251: BGL/BMA/AMA/BGA/AFU/ANE) were typed lipid."""

    def _cls(self, resnames, elements):
        return LoadedUniverse._classify_molecule_type(
            _props(atom_count_fragment=len(elements)), _fragment(resnames, elements))

    def test_man5glcnac2_is_carbohydrate(self):
        # C46H77N2O35 (hydrogens left out)
        assert self._cls(["BGL", "BGL", "BMA", "AMA", "AMA", "AMA", "AMA"],
                         ["C"] * 46 + ["N"] * 2 + ["O"] * 35) == MoleculeType.CARBOHYDRATE

    def test_a_single_ccd_residue_keeps_its_old_type(self):
        # BGL is also a CCD code: alone it is not a glycan
        assert self._cls(["BGL"], ["C"] * 14 + ["O"] * 6) == MoleculeType.LIPID

    def test_not_sugar_shaped_keeps_its_old_type(self):
        # C/O > 2 or phosphorus: the truncated names do not count
        for elements in (["C"] * 30 + ["O"] * 10, ["C"] * 20 + ["O"] * 12 + ["P"]):
            assert self._cls(["AGA", "AMA"], elements) == self._cls(["QQQ", "QQQ"], elements)
            assert self._cls(["AGA", "AMA"], elements) != MoleculeType.CARBOHYDRATE

    def test_lps_with_a_charmm36_glcnac_stays_lipid(self):
        # dm2 zenodo/17253572 (E. coli LPS, C241 O136 P5): 10 of 21 residues
        # were already glycan names; AGLCNA (lipid A) must not tip it over
        old_names = ["AGLC", "AGAL", "AHEP", "AKDO", "AMAN"] * 2
        resnames = old_names + ["AGLCNA"] + ["LIPA"] * 10
        elements = ["C"] * 241 + ["N"] * 4 + ["O"] * 136 + ["P"] * 5
        assert self._cls(resnames, elements) == self._cls(old_names + ["QQQ"] * 11, elements)
        assert self._cls(resnames, elements) != MoleculeType.CARBOHYDRATE

    def test_full_charmm36_names_in_an_n_glycan(self):
        # BGLCNA x2 + BMAN + AMAN x2 (Man3GlcNAc2 core), no phosphorus
        assert self._cls(["BGLCNA", "BGLCNA", "BMAN", "AMAN", "AMAN"],
                         ["C"] * 34 + ["N"] * 2 + ["O"] * 26) == MoleculeType.CARBOHYDRATE

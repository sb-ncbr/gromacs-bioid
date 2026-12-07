"""Batch-3 4.1 — B-14: perceive chemistry ONCE per fragment (cached Mol),
identical outputs, fail-fast family errors, soft timeout."""
from __future__ import annotations

import os
import time

import numpy as np
import MDAnalysis as mda
import pytest
from rdkit.Chem import rdDetermineBonds


def _acetate_fragment(with_charges=True):
    """CH3COO- bonded correctly: CH3 (C0 H1-3) - COO (C4 O5 O6). Optional
    topology partial charges summing to -1 (prmtop/tpr/psf/itp case)."""
    n = 7
    u = mda.Universe.empty(n, n_residues=1, n_segments=1,
                           atom_resindex=[0] * n, trajectory=True)
    u.add_TopologyAttr("elements", ["C", "H", "H", "H", "C", "O", "O"])
    u.add_TopologyAttr("names", [f"A{i}" for i in range(n)])
    u.add_TopologyAttr("resnames", ["ACT"])
    u.add_TopologyAttr("resids", [1])
    u.add_TopologyAttr("segids", ["SEG"])
    u.add_bonds([(0, 4), (0, 1), (0, 2), (0, 3), (4, 5), (4, 6)])
    u.atoms.positions = np.array([
        [0.0, 0.0, 0.0], [0.6, 0.8, 0.0], [0.6, -0.8, 0.0], [-0.9, 0.0, 0.0],
        [1.5, 0.0, 0.0], [2.1, 0.9, 0.0], [2.1, -0.9, 0.0]], dtype=np.float32)
    if with_charges:
        cc = np.array([0.09, 0.0, 0.0, 0.0, 0.67, -0.88, -0.88])
        cc *= -1.0 / cc.sum()
        u.add_TopologyAttr("charges", cc)
    return u.atoms


def _ethanol_fragment():
    """Neutral CH3CH2OH: no topology charges (the charged-ligand fix must
    leave neutral systems byte-identical)."""
    n = 9
    u = mda.Universe.empty(n, n_residues=1, n_segments=1,
                           atom_resindex=[0] * n, trajectory=True)
    u.add_TopologyAttr("elements",
                       ["C", "H", "H", "H", "C", "H", "H", "O", "H"])
    u.add_TopologyAttr("names", [f"A{i}" for i in range(n)])
    u.add_TopologyAttr("resnames", ["ETOH"])
    u.add_TopologyAttr("resids", [1])
    u.add_TopologyAttr("segids", ["SEG"])
    u.add_bonds([(0, 4), (0, 1), (0, 2), (0, 3), (4, 5), (4, 6), (4, 7), (7, 8)])
    u.atoms.positions = np.array([
        [0.0, 0.0, 0.0], [0.6, 0.8, 0.0], [0.6, -0.8, 0.0], [-0.9, 0.0, 0.0],
        [1.5, 0.0, 0.0], [2.0, 0.8, 0.0], [2.0, -0.8, 0.0], [2.7, 0.0, 0.0],
        [3.6, 0.2, 0.0]], dtype=np.float32)
    return u.atoms


def _instance(fragment):
    from src_new.molecules.instances import MoleculeInstance
    return MoleculeInstance(instance_id="inst0", atom_indices=list(fragment.indices))


def _chem_generators():
    from src_new.config.loader import SignaturesConfig
    from src_new.signatures.generators.smiles import (
        SimpleSmilesGenerator, SimpleSmilesGeneratorNoSanitize)
    from src_new.signatures.generators.inchi import InchiKeyGenerator
    from src_new.signatures.generators.selfies import SelfiesGenerator
    cfg = SignaturesConfig()
    return [SimpleSmilesGenerator(cfg), SimpleSmilesGeneratorNoSanitize(cfg),
            InchiKeyGenerator(cfg), SelfiesGenerator(cfg)]


@pytest.fixture(autouse=True)
def _clear_cache():
    from src_new.signatures.generators import _perceive_cache as pc
    pc.clear_cache()
    yield
    pc.clear_cache()


class TestB01NetCharge:
    """4.2 - B-01 [CRITICAL]: net charge reaches bond-order perception;
    charged ligands must no longer produce neutral/acid signatures."""

    ACETATE_KEY = "QTBSBXVTEAMEQO-UHFFFAOYSA-M"   # InChI=1S/C2H4O2/.../p-1

    def _one(self, gen, frag):
        from src_new.signatures.generators import _perceive_cache as pc
        pc.clear_cache()
        return gen._generate(_instance(frag), frag, None)

    def test_acetate_inchikey_with_topology_charges(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        ik = self._one(InchiKeyGenerator(SignaturesConfig()), _acetate_fragment())
        assert ik == self.ACETATE_KEY, (
            f"B-01: charged acetate must not come out as the neutral acid: {ik}")

    def test_acetate_smiles_has_no_bare_proton(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.smiles import SimpleSmilesGenerator
        sm = self._one(SimpleSmilesGenerator(SignaturesConfig()), _acetate_fragment())
        assert "[H+]" not in sm and "([OH])" not in sm, sm
        assert "C(=O)[O-]" in sm, sm

    def test_ladder_recovers_when_topology_has_no_charges(self):
        """No charges attr (PDB/GRO inputs): charge=0 fails (SetNoImplicit
        cannot protonate the carboxyl) and the +-ladder must find -1."""
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        ik = self._one(InchiKeyGenerator(SignaturesConfig()),
                       _acetate_fragment(with_charges=False))
        assert ik == self.ACETATE_KEY, ik

    def test_neutral_system_byte_identical(self):
        """No regression for uncharged molecules (ethanol, no charges attr):
        charge=0 succeeds cleanly -> unchanged signature."""
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        ik = self._one(InchiKeyGenerator(SignaturesConfig()), _ethanol_fragment())
        assert ik == "LFQSCWFLJHTTHZ-UHFFFAOYSA-N", ik  # ethanol canonical key

    def test_regex_retry_deleted(self):
        """The bogus 'input (-3)' regex-retry path must be gone from smiles."""
        import inspect
        from src_new.signatures.generators import smiles as sm_mod
        src = inspect.getsource(sm_mod)
        assert "input\\s" not in src and "input \\(" not in src, (
            "charge-from-error-message regex still present")


class TestB14PerceiveOnce:
    def test_determine_bond_orders_called_once_per_family(self, monkeypatch):
        """B-14: families (smiles-class; inchi/selfies) each perceive at most
        once per fragment — today every generator pays its own build."""
        calls = {"dbo": 0}
        real_dbo = rdDetermineBonds.DetermineBondOrders

        def spy(*a, **k):
            calls["dbo"] += 1
            return real_dbo(*a, **k)

        monkeypatch.setattr(rdDetermineBonds, "DetermineBondOrders", spy)
        frag = _acetate_fragment()
        inst = _instance(frag)
        results = {}
        for gen in _chem_generators():
            results[gen.name] = gen._generate(inst, frag, None)
        assert any(results.values()), results
        assert calls["dbo"] <= 2, (
            f"B-14: {calls['dbo']} perceptions for one fragment — the mol cache "
            "is not effective (families: smiles-class, inchi/selfies)")

    def test_cache_off_matches_cache_on(self, monkeypatch):
        """Behavior-identical: with caching disabled every generator must
        produce the exact same strings as with caching enabled."""
        outs = {}
        for mode in ("off", "on"):
            monkeypatch.setenv("BAT3_PERCEIVE_CACHE_OFF", "1" if mode == "off" else "0")
            from src_new.signatures.generators import _perceive_cache as pc
            pc.clear_cache()
            frag = _acetate_fragment()
            inst = _instance(frag)
            outs[mode] = {g.name: g._generate(inst, frag, None)
                          for g in _chem_generators()}
        assert outs["off"] == outs["on"], (
            {k: (outs["off"][k], outs["on"][k]) for k in outs["off"]
             if outs["off"][k] != outs["on"][k]})

    def test_build_error_is_cached_and_fail_fast(self, monkeypatch):
        """First family member pays the (timed-out) build; every later member
        re-raises the SAME cached error without rebuilding."""
        from src_new.signatures.generators import _perceive_cache as pc

        frag = _acetate_fragment()
        called = {"n": 0}

        def sleepy_builder():
            called["n"] += 1
            time.sleep(2)
            raise AssertionError("must not complete")

        with pytest.raises(pc.PerceiveTimeoutError):
            pc.build_once_cached(frag, "fam", sleepy_builder, timeout_s=1)
        with pytest.raises(pc.PerceiveTimeoutError):
            pc.build_once_cached(frag, "fam", sleepy_builder, timeout_s=1)
        assert called["n"] == 1, "family error was not cached/fail-fast"


def _protein_chain(n_res=20, break_bond_at=None):
    """Bonded poly-ALA chain with a name-exact backbone (per residue:
    N, CA, C, O, CB; peptide bonds C(i)-N(i+1) as required by the
    B-02/B-03 backbone walk). break_bond_at omits peptide C(k)-N(k+1)
    to force the legacy matrix path."""
    atoms_per_res = 5
    names = ["N", "CA", "C", "O", "CB"]
    n = n_res * atoms_per_res
    u = mda.Universe.empty(n, n_residues=n_res, n_segments=1,
                           atom_resindex=[i // atoms_per_res for i in range(n)],
                           trajectory=True)
    u.add_TopologyAttr("elements",
                       [e for _ in range(n_res) for e in ("N", "C", "C", "O", "C")])
    u.add_TopologyAttr("names",
                       [nm for _ in range(n_res) for nm in names])
    u.add_TopologyAttr("resnames", ["ALA"] * n_res)
    u.add_TopologyAttr("resids", list(range(1, n_res + 1)))
    u.add_TopologyAttr("segids", ["PRO"])
    bonds = []
    for k in range(n_res):
        b = k * atoms_per_res
        bonds += [(b, b + 1), (b + 1, b + 2), (b + 2, b + 3), (b + 1, b + 4)]
        if k + 1 < n_res and break_bond_at != k + 1:
            bonds.append((b + 2, (k + 1) * atoms_per_res))  # peptide C->N
    u.add_bonds(bonds)
    u.atoms.positions = np.arange(n * 3, dtype=np.float32).reshape(n, 3) / 10.0
    return u.atoms


class TestB07Perf:
    def test_full_coverage_chain_never_builds_matrices(self, monkeypatch):
        """B-07: the backbone short-circuit must run BEFORE the O(N^2)
        adjacency-matrix allocation; today matrices are built first."""
        from src_new.signatures.generators import fasta
        from src_new.config.loader import SignaturesConfig
        built = {"n": 0}
        real = fasta._mk_residue_atom_adjacency_matrix

        def spy(*a, **k):
            built["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(fasta, "_mk_residue_atom_adjacency_matrix", spy)
        seq = fasta.fragment_to_protseq_map_based(
            _protein_chain(20), SignaturesConfig())
        assert set(seq) == {"A"} and len(seq) == 20, seq
        assert built["n"] == 0, (
            "B-07: matrices built before the short-circuit (8 B/cell @ N^2 "
            "-> ~4 GB runaway on 22k-atom proteins)")

    def test_broken_chain_still_uses_legacy_matrix_path(self, monkeypatch):
        """Parity pin: partial graphs MUST keep the legacy machinery."""
        from src_new.signatures.generators import fasta
        from src_new.config.loader import SignaturesConfig
        built = {"n": 0}
        real = fasta._mk_residue_atom_adjacency_matrix

        def spy(*a, **k):
            built["n"] += 1
            return real(*a, **k)

        monkeypatch.setattr(fasta, "_mk_residue_atom_adjacency_matrix", spy)
        seq = fasta.fragment_to_protseq_map_based(
            _protein_chain(20, break_bond_at=10), SignaturesConfig())
        assert built["n"] == 1 and seq, (built, seq)

    def test_fingerprint_single_index_map(self, monkeypatch):
        """fingerprint must not rebuild indices.tolist() + .index() per bond
        (O(N*B)); 12k-atom fragment must finish well under the audited 3.6 s."""
        import time
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.fingerprint import FingerprintGenerator
        frag = _protein_chain(2400)  # 12000 atoms, ~12k bonds
        inst = _instance(frag)
        t0 = time.perf_counter()
        out = FingerprintGenerator(SignaturesConfig())._generate(inst, frag, None)
        dt = time.perf_counter() - t0
        assert out and dt < 2.0, f"B-07 fingerprint still quadratic: {dt:.2f}s"


def _ua_ethanol_fragment(with_masses=True):
    """United-atom ethanol: CH3(15.035) - CH2(14.027) - OH(17.007), no H atoms
    (GROMOS/ATB-style). With masses inferred implicit H must recover all-atom
    ethanol; without masses the open-valence mode applies."""
    n = 3
    u = mda.Universe.empty(n, n_residues=1, n_segments=1,
                           atom_resindex=[0] * n, trajectory=True)
    u.add_TopologyAttr("elements", ["C", "C", "O"])
    u.add_TopologyAttr("names", ["C1", "C2", "O1"])
    u.add_TopologyAttr("resnames", ["ETOH"])
    u.add_TopologyAttr("resids", [1])
    u.add_TopologyAttr("segids", ["SEG"])
    u.add_bonds([(0, 1), (1, 2)])
    u.atoms.positions = np.array([[0.0, 0.0, 0.0], [1.5, 0.0, 0.0],
                                  [2.7, 0.4, 0.0]], dtype=np.float32)
    if with_masses:
        u.add_TopologyAttr("masses", [15.035, 14.027, 17.007])
    return u.atoms


def _benzene_hless_fragment():
    """H-less benzene ring (PDB ligand style: heavy atoms only, no masses)."""
    n = 6
    u = mda.Universe.empty(n, n_residues=1, n_segments=1,
                           atom_resindex=[0] * n, trajectory=True)
    u.add_TopologyAttr("elements", ["C"] * n)
    u.add_TopologyAttr("names", [f"C{i}" for i in range(n)])
    u.add_TopologyAttr("resnames", ["BEN"])
    u.add_TopologyAttr("resids", [1])
    u.add_TopologyAttr("segids", ["SEG"])
    import math
    u.add_bonds([(i, (i + 1) % 6) for i in range(6)])
    u.atoms.positions = np.array(
        [[1.4 * math.cos(i * math.pi / 3), 1.4 * math.sin(i * math.pi / 3), 0.0]
         for i in range(6)], dtype=np.float32)
    return u.atoms


class TestB10UnitedAtom:
    """4.4 - B-10: united-atom / H-less molecules must not be perceived as
    radicals/carbanions; formula must account for inferred H."""

    ETHANOL_KEY = "LFQSCWFLJHTTHZ-UHFFFAOYSA-N"
    BENZENE_KEY = "UHOVQNZJYSORNB-UHFFFAOYSA-N"

    def _one(self, gen_cls, frag):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators import _perceive_cache as pc
        pc.clear_cache()
        return gen_cls(SignaturesConfig())._generate(_instance(frag), frag, None)

    def test_ethanol_united_atom_recovers_standard_key(self):
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        ik = self._one(InchiKeyGenerator, _ua_ethanol_fragment())
        assert ik == self.ETHANOL_KEY, (
            f"B-10: united-atom ethanol perceived as radicals: {ik}")

    def test_ethanol_united_atom_formula_has_inferred_h(self):
        from src_new.signatures.generators.formula import MolecularFormulaGenerator
        f = self._one(MolecularFormulaGenerator, _ua_ethanol_fragment())
        assert f == "C2H6O", f"B-10: H-less formula {f}"

    def test_ethanol_heavy_variant_emitted(self):
        from src_new.signatures.generators.formula import (
            MolecularFormulaHeavyGenerator)
        hv = self._one(MolecularFormulaHeavyGenerator, _ua_ethanol_fragment())
        assert hv == "C2O", hv

    def test_heavy_variant_not_applicable_for_all_atom(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.formula import (
            MolecularFormulaHeavyGenerator)
        gen = MolecularFormulaHeavyGenerator(SignaturesConfig())
        frag = _acetate_fragment()
        assert not gen.is_applicable(_instance(frag), frag, None)

    BENZENE_TODAY_KEY = "PXCDDPIOUAJVRE-UHFFFAOYSA-N"  # c1c#cc#cc#1 (limited)

    def test_benzene_hless_flagged_not_altered(self):
        """Mass-less H-less (open mode): H counts are not recoverable in
        general (benzene vs cyclohexane is ambiguous; even rdDetermineBonds
        yields the carbyne). Perception stays byte-identical to today,
        but the fragment is FLAGGED h_inferred and the heavy formula is
        emitted so queries have a sane fallback (B-10 evidence class)."""
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators._perceive_cache import _h_deficiency
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        from src_new.signatures.generators.formula import (
            MolecularFormulaGenerator, MolecularFormulaHeavyGenerator)
        frag = _benzene_hless_fragment()
        assert _h_deficiency(frag) == {}, "open mode must be flagged"
        assert self._one(InchiKeyGenerator, frag) == self.BENZENE_TODAY_KEY
        assert self._one(MolecularFormulaGenerator, frag) == "C6"
        assert self._one(MolecularFormulaHeavyGenerator, frag) == "C6"

    def test_all_atom_formula_unchanged(self):
        """Acetate fixture (explicit H, no masses): zero behavior change."""
        from src_new.signatures.generators.formula import MolecularFormulaGenerator
        f = self._one(MolecularFormulaGenerator, _acetate_fragment())
        assert f == "C2H3O2", f

    def test_segment_flag_h_inferred(self):
        """The deficiency must be marked on the segment pipeline record."""
        from src_new.signatures.generators._perceive_cache import _h_deficiency
        assert _h_deficiency(_ua_ethanol_fragment()) is not None
        assert _h_deficiency(_acetate_fragment()) is None


def _frag_from_rdkit_mol(mol):
    """All-atom fragment from an RDKit mol (conformer 0), single residue."""
    import MDAnalysis as _mda
    n = mol.GetNumAtoms()
    els = [a.GetSymbol() for a in mol.GetAtoms()]
    u = _mda.Universe.empty(n, n_residues=1, n_segments=1,
                            atom_resindex=[0] * n, trajectory=True)
    u.add_TopologyAttr("elements", els)
    u.add_TopologyAttr("names", [f"{s}{i}" for i, s in enumerate(els)])
    u.add_TopologyAttr("resnames", ["LIG"])
    u.add_TopologyAttr("resids", [1])
    u.add_TopologyAttr("segids", ["SEG"])
    u.add_bonds([(int(b.GetBeginAtomIdx()), int(b.GetEndAtomIdx()))
                 for b in mol.GetBonds()])
    conf = mol.GetConformer()
    import numpy as _np
    u.atoms.positions = _np.array(
        [list(conf.GetAtomPosition(i)) for i in range(n)], dtype=_np.float32)
    return u.atoms


def _embed_rdkit(smiles, seed=0xF00D):
    """Deterministic ETKDG embedding (+3D stereo tags) of a smiles string."""
    from rdkit import Chem as _C
    from rdkit.Chem import AllChem
    m = _C.AddHs(_C.MolFromSmiles(smiles))
    AllChem.EmbedMolecule(m, randomSeed=seed)
    _C.AssignStereochemistryFrom3D(m)
    return m


class TestB11StereoFrom3D:
    """4.5 - B-11: with 3D coordinates available, InChIKey/SMILES must carry
    stereochemistry (today every key is the flat UHFFFAOYSA block)."""

    L_NICOTINE_KEY = "SNICXCGAKADSCV-JTQLQIEISA-N"     # (S)-nicotine, PubChem
    # verified vs RDKit MolToInchiKey("C/C=C/C") -> carries the /b4-3+ E layer
    TRANS_2BUTENE_KEY = "IAQRGUVFOMOMEM-ONEGZZNKSA-N"

    def _key(self, frag):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        from src_new.signatures.generators import _perceive_cache as pc
        pc.clear_cache()
        return InchiKeyGenerator(SignaturesConfig())._generate(
            _instance(frag), frag, None)

    def test_nicotine_chirality(self):
        frag = _frag_from_rdkit_mol(_embed_rdkit("CN1CCC[C@H]1c1cccnc1"))
        assert self._key(frag) == self.L_NICOTINE_KEY, (
            "B-11: chiral centre lost -> flat key (reference: PubChem nicotine)")

    def test_trans_2butene_ez(self):
        frag = _frag_from_rdkit_mol(_embed_rdkit("C/C=C/C"))
        assert self._key(frag) == self.TRANS_2BUTENE_KEY, (
            "B-11: E/Z geometry lost -> flat key")

    def test_achiral_system_flat_key_unchanged(self):
        """Achiral molecules keep the flat UHFFFAOYSA block (ethanol gate)."""
        ik = self._key(_ethanol_fragment())
        assert ik == "LFQSCWFLJHTTHZ-UHFFFAOYSA-N", ik


def _two_chain_fragment(chainids=True):
    """Chains A and B in ONE unbonded fragment, ALA-GLY alternating, both
    resnumbered from 1 (the interleaving case from probe (c)); each chain has
    intact peptide C-N bonds."""
    names = ["N", "CA", "C", "O", "CB"]
    els = ["N", "C", "C", "O", "C"]
    apr = 5
    res_seq_a = ["ALA", "GLY", "SER", "ALA", "GLY"]
    res_seq_b = ["GLY", "SER", "ALA", "GLY", "SER"]
    n_res = 10
    n = n_res * apr
    u = mda.Universe.empty(n, n_residues=n_res, n_segments=1,
                           atom_resindex=[i // apr for i in range(n)],
                           trajectory=True)
    u.add_TopologyAttr("elements", els * n_res)
    u.add_TopologyAttr("names", names * n_res)
    u.add_TopologyAttr("resnames", res_seq_a + res_seq_b)
    u.add_TopologyAttr("resids", [1, 2, 3, 4, 5] * 2)
    if chainids:
        u.add_TopologyAttr("chainIDs", ["A"] * (apr * 5) + ["B"] * (apr * 5))
    u.add_TopologyAttr("segids", ["PRO"])
    bonds = []
    for k in range(n_res):
        b = k * apr
        bonds += [(b, b + 1), (b + 1, b + 2), (b + 2, b + 3), (b + 1, b + 4)]
        if k + 1 < n_res and (k + 1) % 5 != 0:  # no bond between chains
            bonds.append((b + 2, (k + 1) * apr))
    u.add_bonds(bonds)
    u.atoms.positions = np.arange(n * 3, dtype=np.float32).reshape(n, 3) / 7.0
    return u.atoms


class TestB05PerChainFasta:
    """4.6 - B-05: multi-chain fragments must emit one sequence per chain;
    interleaved/chimeric single strings are identification poison."""

    SEQ_A = "AGSAG"
    SEQ_B = "GSAGS"

    def _run(self, gen_cls, frag, **kw):
        from src_new.config.loader import SignaturesConfig
        gen = gen_cls(SignaturesConfig())
        return gen._generate(_instance(frag), frag, None)

    def test_map_protein_emits_per_chain(self):
        from src_new.signatures.generators.fasta import MapFastaGeneratorProtein
        out = self._run(MapFastaGeneratorProtein, _two_chain_fragment())
        assert isinstance(out, dict), f"no chain split: {out!r}"
        assert out.get("A") == self.SEQ_A and out.get("B") == self.SEQ_B, out

    def test_resname_protein_emits_per_chain(self):
        from src_new.signatures.generators.fasta import ResnameFastaGeneratorProtein
        out = self._run(ResnameFastaGeneratorProtein, _two_chain_fragment())
        assert isinstance(out, dict), f"no chain split: {out!r}"
        assert out.get("A") == self.SEQ_A and out.get("B") == self.SEQ_B, out

    def test_connectivity_split_without_chainids(self):
        from src_new.signatures.generators.fasta import MapFastaGeneratorProtein
        out = self._run(MapFastaGeneratorProtein, _two_chain_fragment(chainids=False))
        assert isinstance(out, dict) and set(out) == {"A", "B"}, out
        assert self.SEQ_A in out.values() and self.SEQ_B in out.values(), out

    def test_single_chain_returns_plain_string_unchanged(self):
        """Payload compatibility: one chain -> exactly today's string."""
        from src_new.signatures.generators.fasta import (
            MapFastaGeneratorProtein, fragment_to_protseq_map_based)
        from src_new.config.loader import SignaturesConfig
        frag = _protein_chain(6)
        out = self._run(MapFastaGeneratorProtein, frag)
        legacy = fragment_to_protseq_map_based(frag, SignaturesConfig())
        assert isinstance(out, str) and out == legacy == "AAAAAA", (out, legacy)

    def test_chain_suffix_canonical_normalization(self):
        from src_new.signatures.canonical import canonical_signature_type
        assert canonical_signature_type("fasta_map_protein[A]") == "residue_sequence_protein"
        assert canonical_signature_type("fasta_resname_nucleic[B]") == "residue_sequence_nucleotide"
        assert canonical_signature_type("smiles") == "smiles"


def _covalent_phenyl_fragment():
    """B-08: all-atom benzyl ligand whose CH2 is bonded to a Cys sulfur in
    ANOTHER segment (cross-fragment bond). Cutting + H-capping the CH2 must
    yield toluene (canonical key), instead of losing the InChIKey entirely
    or re-perceiving the whole molecule from coordinates."""
    import math
    # ring C0-5; H on C1-5 (6-10); CH2 = 11 (its H: 12,13); 14 = ext Cys SG
    n = 15
    u = mda.Universe.empty(n, n_residues=2, n_segments=2,
                           atom_resindex=[0]*14 + [1],
                           residue_segindex=[0, 1],
                           trajectory=True)
    els = ["C"]*6 + ["H"]*5 + ["C", "H", "H", "S"]
    u.add_TopologyAttr("elements", els)
    u.add_TopologyAttr("names", [f"X{i}" for i in range(n)])
    u.add_TopologyAttr("resnames", ["LIG", "CYS"])
    u.add_TopologyAttr("resids", [1, 2])
    u.add_TopologyAttr("segids", ["LIGX", "PROT"])
    bonds = [(i, (i+1) % 6) for i in range(6)]          # ring
    bonds += [(i+1, 6+i) for i in range(5)]             # ring C1-5 - H
    bonds += [(0, 11), (11, 12), (11, 13), (11, 14)]    # CH2 link + cross
    u.add_bonds(bonds)
    pos = [[1.4*math.cos(i*math.pi/3), 1.4*math.sin(i*math.pi/3), 0.0]
           for i in range(6)]
    pos += [[2.5*math.cos((i+1)*math.pi/3), 2.5*math.sin((i+1)*math.pi/3), 0.0]
            for i in range(5)]
    pos += [[2.0, 2.0, 0.0], [2.6, 2.4, 0.0], [1.6, 2.6, 0.0], [4.0, 4.0, 0.0]]
    u.atoms.positions = np.array(pos, dtype=np.float32)
    lig = u.atoms[:14]
    return lig


class TestB08CrossFragmentBonds:
    """4.7 - B-08: bonds leaving the representative fragment must be cut
    (and H-capped) before perception, not KeyError/lost identity."""

    def test_external_bond_filtered_and_capped_key(self):
        from src_new.signatures.generators import _perceive_cache as pc
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        from src_new.config.loader import SignaturesConfig
        frag = _covalent_phenyl_fragment()
        intra = {(min(a), max(a)) for a in pc._intra_bond_pairs(frag)}
        assert all(14 not in pair for pair in intra), intra
        assert len(intra) == 14, intra  # ring6 + C-H5 + ring-CH2 + 2H, cross dropped
        assert pc._external_cut_counts(frag) == {11: 1}
        pc.clear_cache()
        ik = InchiKeyGenerator(SignaturesConfig())._generate(
            _instance(frag), frag, None)
        # toluene ground truth from RDKit (achiral -> flat block)
        assert ik == "YXFVVABEGXRONW-UHFFFAOYSA-N", (
            f"B-08: capped benzyl must perceive as toluene, got {ik}")

    def test_smiles_never_lost_on_crossed_bonds(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.smiles import SimpleSmilesGenerator
        from src_new.signatures.generators import _perceive_cache as pc
        frag = _covalent_phenyl_fragment()
        pc.clear_cache()
        sm = SimpleSmilesGenerator(SignaturesConfig())._generate(
            _instance(frag), frag, None)
        assert sm and "c1ccccc1" in sm and "#" not in sm, sm


    def test_fasta_adjacency_survives_cross_bond(self):
        """A protein fragment with one bond leaving the segment still gets
        its full sequence (was KeyError in the map machinery)."""
        from src_new.signatures.generators import fasta
        from src_new.config.loader import SignaturesConfig
        frag = _protein_chain(6)
        u = frag.universe
        # add an external carbon bonded to residue 2's C atom (index 7)
        import MDAnalysis as _mda
        n = u.atoms.n_atoms
        u2 = _mda.Merge(u.atoms, u.atoms[[0]])  # duplicate first atom as ext
        # rebuild bond topology with a cross bond to the extra atom
        bonds = [tuple(b) for b in u.bonds.indices] + [(7, n)]
        u3 = _mda.Universe.empty(n + 1, n_residues=7, n_segments=1,
                                 atom_resindex=[i // 5 for i in range(n)] + [6],
                                 trajectory=True)
        u3.add_TopologyAttr("elements",
                            list(u.atoms.elements) + ["C"])
        u3.add_TopologyAttr("names", list(u.atoms.names) + ["X1"])
        u3.add_TopologyAttr("resnames", ["ALA"] * 6 + ["UNK"])
        u3.add_TopologyAttr("resids", list(range(1, 8)))
        u3.add_TopologyAttr("segids", ["PRO"])
        u3.add_bonds(bonds)
        u3.atoms.positions = np.vstack(
            [u.atoms.positions, [[99.0, 99.0, 99.0]]]).astype(np.float32)
        prot = u3.atoms[:n]
        seq = fasta.fragment_to_protseq_map_based(prot, SignaturesConfig())
        assert seq == "AAAAAA", seq


class TestB12ProteinBackboneRealCA:
    """4.8 - B-12: protein backbone variant must be the REAL CA atom
    (mirroring the NA selector), keyed by (chain, resindex), with
    chain-aware ATOM/CONECT serials; duplicate pdb variants dropped."""

    def test_backbone_positions_are_real_ca(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.pdb import PDBBackboneGeneratorSanitizeProtein
        frag = _protein_chain(4)
        out = PDBBackboneGeneratorSanitizeProtein(
            SignaturesConfig())._generate(_instance(frag), frag, None)
        lines = [l for l in out.splitlines() if l.startswith("ATOM")]
        assert len(lines) == 4
        ca_positions = frag.atoms.positions[[i * 5 + 1 for i in range(4)]]
        for i, l in enumerate(lines):
            assert l[12:16].strip() == "CA", l          # real CA, not centroid
            x, y, z = float(l[30:38]), float(l[38:46]), float(l[46:54])
            exp = ca_positions[i]
            assert abs(x - exp[0]) < 0.01 and abs(y - exp[1]) < 0.01, (l, exp)

    def test_shared_numbering_chains_no_fallback_crash(self):
        from src_new.signatures.generators.pdb import fragment_to_pdb_biopython
        frag = _two_chain_fragment(chainids=True)
        out = fragment_to_pdb_biopython(frag, only_backbone=False)
        lines = [l for l in out.splitlines() if l.startswith("ATOM")]
        assert len(lines) == frag.n_atoms, len(lines)
        # 'Atom N defined twice' must not happen any more: shared resnums
        # (1..5 in chain A and B) are emitted as two separate chain blocks
        assert any(l[21] == "B" for l in lines), out[:200]

    def test_direct_writer_serials_and_chains(self):
        from src_new.signatures.generators.pdb import fragment_to_pdb_direct
        frag = _two_chain_fragment(chainids=True)
        out = fragment_to_pdb_direct(frag, only_backbone=False, include_bonds=True)
        atom_lines = [l for l in out.splitlines() if l.startswith("ATOM")]
        serials = {int(l[6:11]) for l in atom_lines}
        conect_refs = set()
        for l in out.splitlines():
            if l.startswith("CONECT"):
                conect_refs |= {int(t) for t in l[6:].split()}
        assert conect_refs <= serials, (
            f"CONECT references outside ATOM serials: {conect_refs - serials}")
        # chain letters present, per-chain numbering restarts
        assert any(l[21] == "B" for l in atom_lines)
        resseq_b = [int(l[22:26]) for l in atom_lines if l[21] == "B"]
        assert min(resseq_b) == 1, resseq_b

    def test_registry_drops_duplicate_pdb_variants(self):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.registry import get_default_generators
        names = [g.name for g in get_default_generators(SignaturesConfig())]
        pdb_names = [n for n in names if n.startswith("pdb")]
        assert len(pdb_names) == len(set(pdb_names)), pdb_names
        assert "pdb_not_sanitized_protein" not in pdb_names
        assert "pdb_backbone_not_sanitized_protein" not in pdb_names
        assert "pdb_not_sanitized_nucleic" not in pdb_names
        assert "pdb_backbone_not_sanitized_nucleic" not in pdb_names


class TestB15LipidShorthand:
    """4.9 - B-15: lipid shorthand must cover the common CHARMM names and
    AMBER Lipid21 splits, use LIPID-MAPS-valid abbreviations, and never
    emit the literal 'LIPID'."""

    def _run(self, resnames, molecule_type):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.lipid import LipidShorthandGenerator
        from src_new.molecules.instances import MoleculeInstance
        n = len(resnames) * 2
        u = mda.Universe.empty(n, n_residues=len(resnames), n_segments=1,
                               atom_resindex=[i for i in range(len(resnames))
                                              for _ in range(2)],
                               trajectory=True)
        u.add_TopologyAttr("elements", ["C"] * n)
        u.add_TopologyAttr("resnames", resnames)
        u.add_TopologyAttr("resids", list(range(1, len(resnames) + 1)))
        inst = MoleculeInstance(instance_id="lip", molecule_type=molecule_type)
        return LipidShorthandGenerator(SignaturesConfig())._generate(
            inst, u.atoms, None)

    def test_charmm_pg_and_cardiolipin_mapped(self):
        from src_new.molecules.instances import MoleculeType
        assert self._run(["POPG"], MoleculeType.LIPID) == "PG(16:0/18:1(9Z))"
        assert self._run(["TOCL2"], MoleculeType.LIPID) == \
            "CL(18:1(9Z)/18:1(9Z)/18:1(9Z)/18:1(9Z))"

    def test_cholesterol_valid_lipidmaps_abbrev(self):
        from src_new.molecules.instances import MoleculeType
        assert self._run(["CHL1"], MoleculeType.LIPID) == "ST 27:1;O"

    def test_unmapped_lipid_returns_none_not_literal(self):
        from src_new.molecules.instances import MoleculeType
        assert self._run(["XYLIP"], MoleculeType.LIPID) is None

    def test_lipid21_head_tail_split(self):
        from src_new.molecules.instances import MoleculeType
        assert self._run(["PC", "PA", "OL"], MoleculeType.LIPID) == \
            "PC(16:0/18:1(9Z))"
        assert self._run(["PC", "PA", "PA"], MoleculeType.LIPID) == \
            "PC(16:0/16:0)"


class TestB18SerialWorkerParity:
    """4.10 - B-18: the parallel (snapshot) path must emit EXACTLY the
    serial path's payloads (the mock AtomGroup grouped residues by resid,
    merging same-numbered chains and diverging from production)."""

    def _serial_run(self, config, instance, fragment, facade):
        from src_new.signatures.registry import get_default_generators
        generated = {}
        for gen in get_default_generators(config.signatures):
            try:
                if gen.is_applicable(instance, fragment, facade):
                    sig = gen.generate(instance, fragment, facade)
                    if isinstance(sig, dict):
                        for label, val in sig.items():
                            if val:
                                generated[f"{gen.name}[{label}]"] = val
                    elif sig is not None:
                        generated[gen.name] = sig
            except Exception:
                pass
        return generated

    def test_shared_resid_chains_serial_vs_worker(self):
        from src_new.config.loader import RunConfig
        from src_new.molecules.instances import (
            MoleculeInstance, MoleculeType)
        from src_new.signatures.snapshot import build_signature_snapshot
        from src_new.pipeline_steps.workers import (
            _generate_signatures_worker, _build_mock_facade,
            _build_mock_instance)

        frag = _two_chain_fragment(chainids=True)
        instance = MoleculeInstance(instance_id="t", resnames=["ALA"],
                                    molecule_type=MoleculeType.PROTEIN,
                                    chain_ids=["A", "B"], copy_number=1)
        config = RunConfig()
        # protein-perception is budget-gated in production but wall-unbounded
        # per generator — this parity test targets the sequence/pdb lanes
        for _f in ("smiles", "smiles_not_sanitized", "inchi_key", "inchi_key_standardized",
                   "selfies", "skeleton_fingerprint", "fingerprint"):
            if hasattr(config.signatures, _f):
                setattr(config.signatures, _f, False)

        snapshot = build_signature_snapshot("PROT", frag, instance, None)
        assert snapshot.atom_resindices is not None, \
            "snapshot must carry per-atom residue mapping (B-18)"
        # flag stamp normally provided by the LoadedUniverse facade
        from src_new.loader.universe_facade import SegmentProperty
        snapshot.flags = {
            SegmentProperty.IS_PROTEIN.value: True,
            SegmentProperty.HAS_MULTI_ATOM_RESIDUES.value: True,
            SegmentProperty.HAS_ELEMENTS.value: True,
        }

        worker_out = _generate_signatures_worker((snapshot.__dict__,
                                                  config.to_dict()))
        # serial side: same snapshot-derived instance/facade, LIVE fragment
        serial_out = self._serial_run(config,
                                      _build_mock_instance(snapshot), frag,
                                      _build_mock_facade(snapshot))

        assert worker_out["errors"] == [], worker_out["errors"]
        assert worker_out["generated"] == serial_out, (
            "worker/serial divergence: "
            + str({k: (worker_out["generated"].get(k), serial_out.get(k))
                   for k in set(worker_out["generated"]) | set(serial_out)
                   if worker_out["generated"].get(k) != serial_out.get(k)}))
        # both chains must appear (resid-restart chains are not merged)
        fasta_keys = [k for k in serial_out if k.startswith("fasta_")]
        assert any(k.endswith("[A]") for k in fasta_keys), fasta_keys
        assert any(k.endswith("[B]") for k in fasta_keys), fasta_keys


class TestB01GateChargedLigandGoldens:
    """4.11 gate scope — B-01 auditor-table charged goldens. First block =
    connectivity (must match PubChem grounding), trailing charge suffix =
    net-charge ladder (-4/-1 accepted solutions); the stereo middle block
    comes from the ETKDG-embedded 3D coordinates (B-11, seed-pinned)."""

    # The stereo middle block depends on the ETKDG embedding, which changes
    # between RDKit releases (2024.09: ATP -HUEBKHCJSA-, POPS -FMECKOKGSA-;
    # 2026.09: -WDHZHIADSA-, -JZNYRRKGSA-). The tests therefore compare it
    # with RDKit's own reading of the same embedded coordinates.

    @staticmethod
    def _key_from_coords(smiles, seed):
        from rdkit import Chem as _C
        m = _embed_rdkit(smiles, seed=seed)
        return _C.MolToInchiKey(_C.RemoveHs(m))

    def _run(self, smiles, seed=0xF00D):
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.inchi import InchiKeyGenerator
        from src_new.signatures.generators import _perceive_cache as pc
        mol = _embed_rdkit(smiles, seed=seed)
        frag = _frag_from_rdkit_mol(mol)
        frag.universe.add_TopologyAttr(
            "charges", [float(a.GetFormalCharge()) for a in mol.GetAtoms()])
        pc.clear_cache()
        return InchiKeyGenerator(SignaturesConfig())._generate(
            _instance(frag), frag, None)

    def test_atp4minus(self):
        key = self._run(
            "Nc1ncnc2c1ncn2C3OC(COP(=O)([O-])OP(=O)([O-])OP(=O)([O-])[O-])"
            "C(O)C3O")
        assert key.split("-")[0] == "ZKHQWZAMYRWXGA", key
        assert key.endswith("-J"), key
        assert key.split("-")[1] == self._key_from_coords(
            "Nc1ncnc2c1ncn2C3OC(COP(=O)([O-])OP(=O)([O-])OP(=O)([O-])[O-])"
            "C(O)C3O", 0xF00D).split("-")[1], key

    def test_pops1minus(self):
        key = self._run(
            "CCCCCCCCCCCCCCCC(=O)OCC(COP(=O)([O-])OCC([NH3+])C(=O)[O-])"
            "OC(=O)CCCCCCCC=CCCCCCCCC", seed=2026)
        assert key.split("-")[0] == "OIWCYIUQAVBPGV", key
        assert key.endswith("-M"), key
        assert key.split("-")[1] == self._key_from_coords(
            "CCCCCCCCCCCCCCCC(=O)OCC(COP(=O)([O-])OCC([NH3+])C(=O)[O-])"
            "OC(=O)CCCCCCCC=CCCCCCCCC", 2026).split("-")[1], key

    def test_no_bare_proton_artifact(self):
        """B-01 acceptance rule: no key may come from a [H+]-fragmented
        misfit (the historical 'input (-3)' failure mode)."""
        from src_new.config.loader import SignaturesConfig
        from src_new.signatures.generators.smiles import SimpleSmilesGenerator
        from src_new.signatures.generators import _perceive_cache as pc
        mol = _embed_rdkit(
            "Nc1ncnc2c1ncn2C3OC(COP(=O)([O-])OP(=O)([O-])OP(=O)([O-])[O-])"
            "C(O)C3O")
        frag = _frag_from_rdkit_mol(mol)
        frag.universe.add_TopologyAttr(
            "charges", [float(a.GetFormalCharge()) for a in mol.GetAtoms()])
        pc.clear_cache()
        sm = SimpleSmilesGenerator(SignaturesConfig())._generate(
            _instance(frag), frag, None)
        assert "[H+]" not in sm and ".[H" not in sm, sm

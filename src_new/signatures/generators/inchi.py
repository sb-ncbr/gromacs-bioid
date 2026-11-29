"""InChI key signature generator."""

from __future__ import annotations

import logging

from MDAnalysis import AtomGroup
from rdkit import Chem
from rdkit.Chem import rdDetermineBonds, EditableMol

from ...config.loader import SignaturesConfig
from ...molecules.instances import MoleculeInstance
from ...loader.universe_facade import LoadedUniverse, SegmentProperty
from ..base import SignatureGenerator
from ._perceive_cache import (
    build_once_cached, build_once_family_mol, assign_stereo_from_3d)

logger = logging.getLogger("base")


class InchiKeyGenerator(SignatureGenerator):
    """InChI Key generator using RDKit."""
    
    name = "inchi_key"
    real_atoms_only = True  # 2026-11-21 (mdval audit item 4): no Drude/LP particles
    signature_type = "inchikey"
    
    def __init__(self, config: SignaturesConfig) -> None:
        super().__init__(config)
    
    def _is_applicable(
        self,
        instance: MoleculeInstance,
        fragment: AtomGroup,
        facade: LoadedUniverse,
    ) -> bool:
        segment_name = fragment.segids[0] if len(fragment.segids) > 0 else ""
        props = facade.get_segment_properties(segment_name)
        
        # Need elements
        if not props.flags.get(SegmentProperty.HAS_ELEMENTS.value, False):
            return False
        
        # Need at least 2 atoms
        if fragment.n_atoms < 2:
            return False
        
        # Don't process too large molecules
        if fragment.n_atoms > self.config.smiles_maximum_number_of_atoms:
            return False
        
        # Check all atoms are interconnected via bonds
        atom_indices = {int(idx): i for i, idx in enumerate(fragment.atoms.indices)}
        is_atom_bonded = [False] * len(atom_indices)
        
        try:
            for atom_idx1, atom_idx2 in fragment.bonds.indices:
                # B-08: skip endpoints outside the fragment
                i1 = atom_indices.get(int(atom_idx1))
                i2 = atom_indices.get(int(atom_idx2))
                if i1 is not None:
                    is_atom_bonded[i1] = True
                if i2 is not None:
                    is_atom_bonded[i2] = True
        except Exception:
            return False
        
        if not all(is_atom_bonded):
            return False
        
        return True
    
    def _generate(
        self,
        instance: MoleculeInstance,
        fragment: AtomGroup,
        facade: LoadedUniverse,
    ) -> str:
        # B-14 (red-team 4.1): shared perceive-once cache families
        # "rdkit_once" (inchi == selfies, byte-identical build); the cached
        # pristine Mol is copied here, so RemoveHs stays private.
        # W3.1 P24 follow-up: carbohydrate segments skip bond-order
        # determination — the glycan path (glycan_composition) carries
        # the identity and the InChIKey is computed from the
        # connectivity mol either way (1IGT E/F: the key is identical
        # whether the ladder times out at 120 s or 300 s, so the run
        # only burns budget).
        from ...molecules.instances import MoleculeType
        skip_dbo = instance.molecule_type == MoleculeType.CARBOHYDRATE
        molecule = build_once_cached(
            fragment, "rdkit_once",
            lambda: build_once_family_mol(
                fragment, skip_bond_orders=skip_dbo),
            timeout_s=getattr(self.config, "perceive_timeout_s", 300),
        )
        # B-11 (red-team 4.5): stereo from 3D on the private copy
        assign_stereo_from_3d(molecule, fragment)

        molecule = Chem.RemoveHs(molecule, sanitize=False)
        
        inchi_key = Chem.MolToInchiKey(molecule)
        return inchi_key


class InchiKeyStandardizedGenerator(InchiKeyGenerator):
    """InChIKey of the standardised molecule: charges neutralised
    (rdMolStandardize.Uncharger) and the canonical tautomer.

    2026-11-29 (g2 audit item 5): bond-order perception of H-poor ligands
    sometimes lands on an enolate or charged tautomer of a real compound
    (MDposit 2442/2757/3061/3361: C=C([O-])N1CCC(...)CC1 for the acetyl
    amide CC(=O)N1CCC(...)CC1, PubChem 146018721). Neither the key nor its
    first block is in PubChem, so the molecule went unidentified. Emitted
    only when it differs from inchi_key (None otherwise: not applicable);
    verification still compares skeletons with the simulation.
    """

    name = "inchi_key_standardized"
    # tautomer enumeration grows with size; drug-like molecules only
    MAX_HEAVY_ATOMS = 100

    def _is_applicable(self, instance, fragment, facade) -> bool:
        from ...molecules.instances import MoleculeType
        if instance.molecule_type == MoleculeType.CARBOHYDRATE:
            return False
        try:
            heavy = int(sum(1 for e in fragment.atoms.elements if str(e).strip().upper() != "H"))
        except Exception:
            return False
        if heavy > self.MAX_HEAVY_ATOMS:
            return False
        return super()._is_applicable(instance, fragment, facade)

    def _generate(self, instance, fragment, facade) -> str | None:
        molecule = build_once_cached(
            fragment, "rdkit_once",
            lambda: build_once_family_mol(fragment),
            timeout_s=getattr(self.config, "perceive_timeout_s", 300),
        )
        assign_stereo_from_3d(molecule, fragment)
        molecule = Chem.RemoveHs(molecule, sanitize=False)
        return standardized_inchikey(molecule)


def standardized_inchikey(molecule) -> str | None:
    """InChIKey of the neutralised canonical tautomer of molecule, or None
    when it equals the plain key or the molecule cannot be sanitised."""
    from rdkit.Chem.MolStandardize import rdMolStandardize
    plain = Chem.MolToInchiKey(molecule)
    try:
        mol = Chem.Mol(molecule)
        Chem.SanitizeMol(mol)
        mol = rdMolStandardize.Uncharger().uncharge(mol)
        enumerator = rdMolStandardize.TautomerEnumerator()
        enumerator.SetMaxTautomers(200)
        enumerator.SetMaxTransforms(1000)
        mol = enumerator.Canonicalize(mol)
        key = Chem.MolToInchiKey(mol)
    except Exception as exc:  # unsanitizable perception: nothing to standardise
        logger.debug("inchi_key_standardized: %s", exc)
        return None
    return key if key and key != plain else None


def _fragment_to_rdkit_atoms(
    fragment: AtomGroup,
    atom_idx_to_index: dict[int, int],
    molecule: EditableMol,
) -> dict[int, int]:
    """Add atoms from fragment to RDKit molecule."""
    idx_atom_to_rdkit = {}
    for atom_idx in fragment.atoms.indices:
        atom_elem = str(fragment.atoms.elements[atom_idx_to_index[atom_idx]]).title()
        atom = Chem.Atom(atom_elem)
        atom.SetNoImplicit(True)
        idx_atom_to_rdkit[atom_idx] = molecule.AddAtom(atom)
    return idx_atom_to_rdkit


def _fragment_to_rdkit_bonds(
    fragment: AtomGroup,
    atom_idx_to_rdkit_idx: dict[int, int],
    molecule: EditableMol,
) -> None:
    """Add bonds from fragment to RDKit molecule."""
    from ._perceive_cache import _intra_bond_pairs
    for atom_idx1, atom_idx2 in _intra_bond_pairs(fragment):
        atom_idx1_rdkit = atom_idx_to_rdkit_idx[atom_idx1]
        atom_idx2_rdkit = atom_idx_to_rdkit_idx[atom_idx2]
        molecule.AddBond(atom_idx1_rdkit, atom_idx2_rdkit, Chem.BondType.SINGLE)

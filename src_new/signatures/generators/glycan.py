"""Glycan composition signature generator."""

from __future__ import annotations

import logging
from collections import Counter

from MDAnalysis import AtomGroup

from ...config.loader import SignaturesConfig
from ...molecules.instances import MoleculeInstance, MoleculeType
from ...loader.universe_facade import LoadedUniverse
from ..forcefield_maps import CHARMM_TRUNCATED_GLYCANS, GLYCAN_FORCEFIELD_MAPS
from ..base import SignatureGenerator

logger = logging.getLogger("base")


class GlycanCompositionGenerator(SignatureGenerator):
    """Glycan composition generator using force-field maps."""
    
    name = "glycan_composition"
    signature_type = "glycan_composition"
    
    def __init__(self, config: SignaturesConfig) -> None:
        super().__init__(config)
    
    def _is_applicable(
        self,
        instance: MoleculeInstance,
        fragment: AtomGroup,
        facade: LoadedUniverse,
    ) -> bool:
        return instance.molecule_type == MoleculeType.CARBOHYDRATE
    
    def _generate(
        self,
        instance: MoleculeInstance,
        fragment: AtomGroup,
        facade: LoadedUniverse,
    ) -> str:
        # wave-2 item 8b: consult ALL forcefield/CCD maps (union) — the
        # charmm36-only lookup dropped GLYCAM and CCD codes as 'X'.
        ff_maps: dict[str, str] = {}
        for mapping in GLYCAN_FORCEFIELD_MAPS.values():
            ff_maps.update(mapping)
        
        # Count monosaccharide classes
        class_counts = Counter()
        
        try:
            residues = [(str(r.resname).upper(), r.atoms) for r in fragment.residues]
        except TypeError:  # resname-only fragments
            residues = [(str(rn).upper(), None) for rn in fragment.residues.resnames]
        for resname_upper, atoms in residues:
            if resname_upper in ff_maps:
                class_counts[ff_maps[resname_upper]] += 1
            elif resname_upper in CHARMM_TRUNCATED_GLYCANS:
                # 2026-11-29: a truncated CHARMM name (BGL = BGLC or BGLCNA)
                plain, with_n = CHARMM_TRUNCATED_GLYCANS[resname_upper]
                class_counts[with_n if _has_nitrogen(atoms) else plain] += 1
            else:
                # Unmapped residue - use "X"
                class_counts["X"] += 1
        
        # Build composition string like Hex(3)HexNAc(2)dHex(1)
        # Sort classes alphabetically
        sorted_classes = sorted(class_counts.keys())
        parts = []
        for cls in sorted_classes:
            count = class_counts[cls]
            parts.append(f"{cls}({count})")
        
        return "".join(parts)


def _has_nitrogen(atoms) -> bool:
    try:
        return any(str(e).strip().upper() == "N" for e in atoms.elements)
    except Exception:
        return False

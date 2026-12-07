from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import MDAnalysis
from MDAnalysis import Universe, AtomGroup

from ..config.loader import RunConfig
from ..input.models import LoadDecision
from ..loader.metal_scan import ION_CHANNEL_VOCAB
from ..loader.repair import RepairReport
from ..molecules.instances import (
    CG_ION_RESNAMES,
    CG_LIPID_RESNAMES,
    CG_WATER_BEADS,
    CG_WATER_RESNAMES,
    LIPID_RESNAMES,
    WATER_RESNAMES,
    MoleculeInstance,
    MoleculeType,
)
from ..molecules.lipid_names import (
    LIPID21_HEADS, LIPID21_TAILS, MARTINI_SHORTHAND, neutral_glycerolipid_shorthand)
from ..molecules.nucleic_acid import (
    has_cross_residue_phosphodiester,
    normalize_nucleic_resname,
    residue_has_sugar_phosphate,
)
from ..results.results_manager import ResultsManager

logger = logging.getLogger("base")

# F-27 (2026-10-05): single source of truth is src_new/constants.py
# (byte-value-identical promotion from src.constants, md5-verified).
# The old try/except "isolated execution" fallback carried SUBSET copies
# (20/54 residues, 15/80 nucleic codes) = silent degraded classification;
# deleted per ruling so this module always uses the canonical tables.
from ..constants import KNOWN_RESIDUE_CODES, KNOWN_NUCLEIC_ACIDS_CODES


class SegmentProperty(str, Enum):
    HAS_ELEMENTS = "has_elements"
    HAS_MASSES = "has_masses"
    HAS_POSITIONS = "has_positions"
    HAS_NAMES = "has_names"
    HAS_UNIQUE_NAMES = "has_unique_names"
    IS_PROTEIN = "is_protein"
    IS_NUCLEIC = "is_nucleic"
    HAS_MULTI_ATOM_RESIDUES = "has_multi_atom_residues"


class UniverseParameter(str, Enum):
    ATOM_COUNT = "atom_count"
    RESIDUE_COUNT = "residue_count"
    SEGMENT_COUNT = "segment_count"
    FRAGMENT_COUNT = "fragment_count"


@dataclass
class SegmentProperties:
    atom_count_total: int = 0
    atom_count_fragment: int = 0
    residue_count: int = 0
    bond_count_total: int = 0
    bond_count_fragment: int = 0
    molecule_count: int = 0
    flags: dict[str, bool] = field(default_factory=dict)
    # Enhanced nucleic acid recognition audit trail (wave-7):
    # "name" = tier-1 resname match, "structure" = tier-2 structural probe,
    # "legacy_*" = enhanced mode disabled, "none" = not nucleic.
    na_detection: str = "none"
    na_structural_promotions: int = 0

    def to_dict(self) -> dict:
        return {
            "atom_count_total": self.atom_count_total,
            "atom_count_fragment": self.atom_count_fragment,
            "residue_count": self.residue_count,
            "bond_count_total": self.bond_count_total,
            "bond_count_fragment": self.bond_count_fragment,
            "molecule_count": self.molecule_count,
            "na_detection": self.na_detection,
            "na_structural_promotions": self.na_structural_promotions,
            **self.flags,
        }


# bughunt BH-001: only these single-atom elements may be typed ION (and
# thereby reach the ELEMENT ground-truth rule): channel-vocab metals and
# halides plus the noble gases. A lone C/O/N/P atom is a broken fragment,
# not an ion. Uppercase to match the classifier's element normalisation.
_SINGLE_ATOM_ION_ELEMENTS: frozenset[str] = frozenset(
    {s.upper() for s in ION_CHANNEL_VOCAB}
    | {"HE", "NE", "AR", "KR", "XE", "RN"}
)

# B4 (BH-002): free-ion coordination edge vocabulary for the segmentation
# cut — the ion-channel METALS only. Halides are covalent substituents on
# small molecules (gefitinib C-Cl/C-F) and must never be cut; noble gases
# never coordinate.
_COORDINATION_METALS: frozenset[str] = frozenset(
    {s.upper() for s in ION_CHANNEL_VOCAB} - {"CL", "F", "I", "BR"}
)


class LoadedUniverse:
    """Facade wrapping a loaded+repaired MDAnalysis Universe.
    
    Analyzes segments, extracts fragments, records results, and produces
    MoleculeInstance objects for downstream deduplication.
    """
    
    # Enhanced nucleic acid recognition thresholds (wave-7). The acceptance
    # fraction keeps its historic 0.8 semantics (atom-resname weighted).
    # Segments with less than probe_floor tier-1 coverage are never probed
    # structurally (pure-ligand systems must not pay or risk false hits).
    _NA_ACCEPTANCE = 0.8
    _NA_STRUCTURAL_PROBE_FLOOR = 0.3

    def __init__(
        self,
        universe: Universe,
        decision: LoadDecision,
        repair_report: RepairReport,
        results: ResultsManager | None = None,
        filter_segments: set[str] | None = None,
        enhanced_nucleic_recognition: bool = True,
    ):
        self.universe = universe
        self.decision = decision
        self.repair_report = repair_report
        self.results = results
        self.filter_segments = filter_segments or set()
        self.enhanced_nucleic_recognition = enhanced_nucleic_recognition
        self._segments: set[str] = set()
        self._segment_properties: dict[str, SegmentProperties] = {}
        # A-13 (red-team 3.8): caches — get_fragment was re-selecting whole
        # segment AtomGroups and recomputing fragments and representatives on
        # every call (>=5 times per segment).
        self._selected_cache: dict[str, AtomGroup] = {}
        self._rep_cache: dict[str, AtomGroup] = {}
        # 2026-11-21 (mdval audit item 5): pseudo particles (Drude, lone
        # pairs, virtual sites) never enter a fragment — signatures,
        # compositions and copy clustering see real atoms only. The atoms
        # stay in the universe (system export, selectors).
        self._pseudo_mask = self._resolve_pseudo_mask(universe, repair_report)
        self._analyze()
        self._discover_virtual_segments()
        self._record_summary()
    
    @staticmethod
    def _resolve_pseudo_mask(universe, repair_report):
        """Boolean mask over universe atoms (None when there are none):
        the repair step's finding, else detected here (facades built
        without a repair run)."""
        import numpy as _np
        idx = getattr(repair_report, "pseudo_indices", None)
        if idx is None:
            try:
                from .repair import find_pseudo_particles
                idx = find_pseudo_particles(universe)
            except Exception:
                idx = []
        if not len(idx):
            return None
        mask = _np.zeros(universe.atoms.n_atoms, dtype=bool)
        mask[_np.asarray(idx, dtype=_np.int64)] = True
        return mask

    def _chem_atoms(self, atoms: AtomGroup) -> AtomGroup:
        """2026-11-21 (mdval audit item 5): `atoms` without pseudo
        particles; unchanged when it holds nothing else."""
        if self._pseudo_mask is None or len(atoms) == 0:
            return atoms
        keep = ~self._pseudo_mask[atoms.indices]
        if keep.all() or not keep.any():
            return atoms
        return atoms[keep]

    def _is_polymer_segment(self, selected: AtomGroup) -> bool:
        """Check if segment is a polymer (protein or nucleic acid).
        
        Args:
            selected: AtomGroup for the segment.
            
        Returns:
            True if >= 80% of residues are known protein or nucleic acid residues.
        """
        if not hasattr(selected.atoms, 'resnames'):
            return False
        
        resnames = selected.atoms.resnames
        if len(resnames) == 0:
            return False
        
        # Count how many residues are known protein/nucleic acid
        known_count = sum(
            1 for rn in resnames
            if rn.upper() in KNOWN_RESIDUE_CODES or rn.upper() in KNOWN_NUCLEIC_ACIDS_CODES
        )
        
        # Return True if >= 80% are known
        return known_count / len(resnames) >= 0.8
    
    def _analyze(self) -> None:
        """Analyze all segments in the universe."""
        all_segments = set(self.universe.segments.segids)
        
        if self.filter_segments:
            self._segments = all_segments & self.filter_segments
        else:
            self._segments = all_segments
        
        for segment_name in self._segments:
            selected = self.universe.atoms[self.universe.atoms.segids == segment_name]
            props = SegmentProperties()
            
            props.atom_count_total = len(selected.atoms)
            props.bond_count_total = len(selected.bonds) if hasattr(selected.atoms, 'bonds') else 0
            
            # Get representative fragment using same logic as get_fragment
            fragment = self.get_fragment(segment_name)
            # 2026-11-21 (mdval audit item 5): compared and flagged without
            # pseudo particles (the fragment never holds them)
            chem = self._chem_atoms(selected)
            
            if len(fragment.atoms) == len(chem.atoms):
                # Fallback case: no bonds or representative == whole segment
                props.atom_count_fragment = len(chem.atoms)
                props.bond_count_fragment = len(chem.bonds) if hasattr(chem.atoms, "bonds") else 0
                try:
                    fragments = self._seg_fragments(selected)
                except MDAnalysis.exceptions.NoDataError:
                    fragments = []
                props.molecule_count = 1 if segment_name in getattr(self, '_chain_union', set()) else (len(fragments) if fragments else 1)
                props.residue_count = len(selected.residues)
            else:
                # Real connected sub-fragment
                props.atom_count_fragment = len(fragment.atoms)
                props.bond_count_fragment = len(fragment.bonds) if hasattr(fragment.atoms, 'bonds') else 0
                try:
                    fragments = self._seg_fragments(selected)
                except MDAnalysis.exceptions.NoDataError:
                    fragments = []
                # A-09 (red-team 3.6): copies = size of the representative's
                # own species cluster — not the raw fragment count, which
                # swept unrelated ions/ligands into the copy number (1920:
                # copies=80 incl. Cl/Na; 1567: copies=2 for one duplex).
                pool = self._polymer_fragments(selected, segment_name) or list(fragments)
                rep_src = max(pool, key=lambda f: len(f.atoms))
                rep_key = self._species_key(rep_src)
                props.molecule_count = sum(
                    1 for f in fragments if self._species_key(f) == rep_key)
                props.residue_count = len(fragment.residues)
            
            # Compute flags using the same representative fragment
            props.flags, na_meta = self._compute_flags(chem, fragment)
            props.na_detection = na_meta["na_detection"]
            props.na_structural_promotions = na_meta["na_structural_promotions"]
            
            self._segment_properties[segment_name] = props
    
    def _compute_flags(
        self, selected: AtomGroup, representative: AtomGroup | None
    ) -> tuple[dict[str, bool], dict[str, Any]]:
        """Compute boolean flags for a segment.

        Returns: (flags, na_meta) where na_meta carries the wave-7 nucleic
        acid detection audit trail.
        """
        flags = {}
        na_meta = {"na_detection": "none", "na_structural_promotions": 0}
        
        # Chemistry/typing flags are computed on the representative fragment
        # (v3.143: was the whole segment — ions/waters/virtual sites sharing a
        # segid silently untyped the real molecule, red-team A-01/A-03).
        flag_scope = representative if representative is not None else selected
        
        # HAS_ELEMENTS: all non-empty over REAL atoms (v3.143: massless
        # virtual sites no longer veto the representative's chemistry, A-11).
        if hasattr(flag_scope.atoms, 'elements'):
            pseudo = self._pseudo_atom_indices(flag_scope.atoms)
            elems = flag_scope.atoms.elements
            flags[SegmentProperty.HAS_ELEMENTS.value] = all(
                elems[i] for i in range(len(elems)) if i not in pseudo
            )
        else:
            flags[SegmentProperty.HAS_ELEMENTS.value] = False
        
        # HAS_MASSES: all > 0
        if hasattr(selected.atoms, 'masses'):
            flags[SegmentProperty.HAS_MASSES.value] = all(m > 0 for m in selected.atoms.masses)
        else:
            flags[SegmentProperty.HAS_MASSES.value] = False
        
        # HAS_POSITIONS
        # dm1 audit (L2): placeholder coordinates of a topology-only load are not positions
        from .coordinates import coordinates_absent
        flags[SegmentProperty.HAS_POSITIONS.value] = (
            hasattr(selected.atoms, 'positions') and not coordinates_absent(selected))
        
        # HAS_NAMES
        if hasattr(selected.atoms, 'names'):
            flags[SegmentProperty.HAS_NAMES.value] = any(n for n in selected.atoms.names)
        else:
            flags[SegmentProperty.HAS_NAMES.value] = False
        
        # HAS_UNIQUE_NAMES: within each residue of the representative fragment, names unique
        if representative is not None and hasattr(representative.atoms, 'names'):
            unique = True
            for residue in representative.residues:
                names = list(residue.atoms.names)
                if len(names) != len(set(names)):
                    unique = False
                    break
            flags[SegmentProperty.HAS_UNIQUE_NAMES.value] = unique
        else:
            flags[SegmentProperty.HAS_UNIQUE_NAMES.value] = False
        
        # IS_PROTEIN (use 80% threshold like _is_polymer_segment). A lone
        # residue is a monomer: a free amino acid (or a ligand that merely
        # carries an amino-acid resname, 4481's 114-atom "ASP") falls
        # through to the composition rules like any other small molecule.
        if hasattr(flag_scope.atoms, 'resnames'):
            resnames = flag_scope.atoms.resnames
            known_count = sum(
                1 for rn in resnames if rn.upper() in KNOWN_RESIDUE_CODES
            )
            flags[SegmentProperty.IS_PROTEIN.value] = (
                len(resnames) > 0 and known_count / len(resnames) >= 0.8
                and len(flag_scope.residues) >= 2
            )
        else:
            flags[SegmentProperty.IS_PROTEIN.value] = False
        
        # IS_NUCLEIC (80% atom-resname threshold; wave-7 two-tier logic)
        is_nucleic, na_detection, na_promotions = self._classify_nucleic(
            flag_scope, representative
        )
        flags[SegmentProperty.IS_NUCLEIC.value] = is_nucleic
        na_meta = {
            "na_detection": na_detection,
            "na_structural_promotions": na_promotions,
        }
        
        # HAS_MULTI_ATOM_RESIDUES
        if representative is not None:
            flags[SegmentProperty.HAS_MULTI_ATOM_RESIDUES.value] = any(
                len(res.atoms) > 1 for res in representative.residues
            )
        else:
            flags[SegmentProperty.HAS_MULTI_ATOM_RESIDUES.value] = False

        return flags, na_meta

    def _classify_nucleic(
        self, selected: AtomGroup, representative: AtomGroup | None
    ) -> tuple[bool, str, int]:
        """Classify a segment as nucleic acid (wave-7).

        Two modes:
          - enhanced_nucleic_recognition=False: bit-for-bit legacy behavior
            (closed KNOWN_NUCLEIC_ACIDS_CODES table, 80% atom-resname gate).
          - True (default): tier-1 liberal resname normalization; if the
            80% gate is missed but coverage beats the probe floor, a tier-2
            structural probe promotes residues with the full sugar-phosphate
            fingerprint - but only when a mandatory cross-residue
            phosphodiester bond exists in the representative fragment, so
            cofactors (CoA, ATP, NAD, FAD, free nucleotides) can never be
            promoted. Bondless fragments simply cannot promote (graceful).

        Returns: (is_nucleic, detection_tier, promoted_resname_count).
        """
        if not hasattr(selected.atoms, "resnames"):
            return False, "none", 0

        resnames = selected.atoms.resnames
        atom_total = len(resnames)
        if atom_total == 0:
            return False, "none", 0

        # v3.143 (A-08): a single residue is NEVER a nucleic acid — free
        # nucleosides/nucleotides ('A', 'DA', 'G5') and ligands that collide
        # with base codes (DTX = digitoxigenin, fixture 4725) typed as NUCLEIC.
        n_residues = len(set(int(r) for r in selected.atoms.resindices)) \
            if hasattr(selected.atoms, "resindices") else 0
        if n_residues < 2:
            return False, "none", 0

        if not self.enhanced_nucleic_recognition:
            known_count = sum(
                1 for rn in resnames if rn.upper() in KNOWN_NUCLEIC_ACIDS_CODES
            )
            verdict = known_count / atom_total >= self._NA_ACCEPTANCE
            return verdict, ("legacy_name" if verdict else "none"), 0

        # Tier 1 must be a strict SUPERSET of the legacy table: the live
        # src.constants table already covers terminal codes and many modified
        # bases (PSU, H2U, 5MC, ...). The normalizer adds the long tail the
        # table cannot enumerate. Union -> no behavior regression possible.
        known_count = sum(
            1
            for rn in resnames
            if rn.upper() in KNOWN_NUCLEIC_ACIDS_CODES
            or normalize_nucleic_resname(rn) is not None
        )
        tier1_fraction = known_count / atom_total
        if tier1_fraction >= self._NA_ACCEPTANCE:
            return True, "name", 0

        if tier1_fraction < self._NA_STRUCTURAL_PROBE_FLOOR or representative is None:
            return False, "none", 0

        # Tier-2 structural probe: mandatory phosphodiester linkage guard.
        if not has_cross_residue_phosphodiester(representative):
            return False, "none", 0

        fingerprint_cache: dict[str, bool] = {}
        promoted_atoms = 0
        for residue in representative.residues:
            resname = residue.resname.strip().upper()
            if (
                resname in KNOWN_NUCLEIC_ACIDS_CODES
                or normalize_nucleic_resname(resname) is not None
            ):
                continue
            verdict = fingerprint_cache.get(resname)
            if verdict is None:
                verdict = residue_has_sugar_phosphate(list(residue.atoms.names))
                fingerprint_cache[resname] = verdict
            if verdict:
                promoted_atoms += len(residue.atoms)

        if (known_count + promoted_atoms) / atom_total >= self._NA_ACCEPTANCE:
            promotions = sum(1 for v in fingerprint_cache.values() if v)
            return True, "structure", promotions
        return False, "none", 0
    
    def _record_summary(self) -> None:
        """Record summary data to results manager."""
        if self.results is None:
            return
        
        for segment_name, props in self._segment_properties.items():
            self.results.set_data(f"universe/segments/{segment_name}/properties", props.to_dict())
        
        self.results.set_data("universe/parameters/atom_count", self.get_parameter(UniverseParameter.ATOM_COUNT))
        self.results.set_data("universe/parameters/residue_count", self.get_parameter(UniverseParameter.RESIDUE_COUNT))
        self.results.set_data("universe/parameters/segment_count", self.get_parameter(UniverseParameter.SEGMENT_COUNT))
        self.results.set_data("universe/parameters/fragment_count", self.get_parameter(UniverseParameter.FRAGMENT_COUNT))
        self.results.set_data("universe/repair_report", self.repair_report.to_dict())
        self.results.set_data("universe/decision", self.decision.to_dict())
        self.results.set_data("universe/segment_list", sorted(self._segments))
        truncated = getattr(self, "_virtual_truncated", None)
        if truncated:
            # A-10: visible record of species dropped by the 64-per-segment cap
            self.results.set_data("universe/virtual_segments_truncated", truncated)
    
    _MAX_VIRTUAL_PER_SEGMENT = 64

    @staticmethod
    def _species_key(frag) -> tuple:
        """Cheap structural identity for copy clustering.

        A-10 (red-team 3.5): the formula-only key (atom count, residue count,
        sorted element counts) collides for ISOMERS — ATP vs dGTP
        (C10H16N5O13P3), glucose vs galactose, enantiomers — and only
        members[0] was ever identified. Extend with a sorted resname multiset
        and sorted bonded element-pair counts; enantiomers/tautomers still
        share a key (graphically indistinguishable at this price).
        """
        import collections
        try:
            elems = [(e or "?").upper() for e in frag.atoms.elements]
        except Exception:
            elems = ["?"] * len(frag.atoms)
        comp = tuple(sorted(collections.Counter(elems).items()))
        try:
            resnames = tuple(sorted(
                (r.resname or "?").strip().upper() for r in frag.residues))
        except MDAnalysis.exceptions.NoDataError:
            # universes without resname attrs (raw LAMMPS data loads)
            resnames = ("?",) * len(frag.residues)
        try:
            pair_ctr: collections.Counter = collections.Counter()
            idx2el = {a.index: elems[i] for i, a in enumerate(frag.atoms)}
            for b in frag.bonds:
                pair_ctr[tuple(sorted((idx2el[b.atoms[0].index],
                                       idx2el[b.atoms[1].index])))] += 1
            bond_pairs = tuple(sorted(pair_ctr.items()))
        except Exception:
            bond_pairs = ()
        return (len(frag.atoms), len(frag.residues), comp, resnames, bond_pairs)

    def _are_broken_chain_pieces(self, poly: list) -> bool:
        """F2 (A2) / W3.1-1: True only when the polymer fragments are
        pieces of ONE broken chain — same polymer type, unique
        (resid, icode), consecutive-in-sequence ranges with gaps
        plausible for missing residues — while never mistaking
        DIFFERENT molecules for pieces of one chain:

        * a single chain-meaningless segid (prmtop/GRO "SYSTEM") holds
          the whole system, so its polymer fragments are separate
          molecules (W3 regression: M01/M05/M07 collapsed);
        * chainIDs or topology molecule numbers (prmtop
          ATOMS_PER_MOLECULE) spanning > 1 chain/molecule mean
          different chains;
        * repeated (resid, icode) means copies (homo-oligomers), and
          copies are counted by species cluster — never unioned into
          molecule_count 1.

        Identical species keys alone do NOT veto the union: pieces of
        one broken homopolymer chain share their composition key
        (A2's mol1 contract).
        """
        try:
            universe_segids = {str(g).strip().upper()
                               for g in set(self.universe.atoms.segids)}
        except MDAnalysis.exceptions.NoDataError:
            universe_segids = set()
        if len(universe_segids) <= 1 and (
                not universe_segids
                or universe_segids <= {"SYSTEM", "SYS", "0", "1", ""}):
            return False
        try:
            cids = {str(c) for f in poly for c in set(f.atoms.chainIDs)}
            if len(cids) > 1:
                return False
        except MDAnalysis.exceptions.NoDataError:
            pass
        try:
            molnums = {int(m) for f in poly for m in set(f.atoms.molnums)}
            if len(molnums) > 1:
                return False
        except MDAnalysis.exceptions.NoDataError:
            pass

        def _ptype(f) -> str:
            prot = nuc = 0
            for r in f.residues:
                rn = str(getattr(r, "resname", "") or "").strip().upper()
                if rn in KNOWN_RESIDUE_CODES:
                    prot += 1
                elif rn in KNOWN_NUCLEIC_ACIDS_CODES:
                    nuc += 1
            if prot > 0 and prot >= nuc:
                return "protein"
            if nuc > 0:
                return "nucleic"
            return "other"

        if len({_ptype(f) for f in poly}) != 1:
            return False

        seen: set = set()
        ranges: list = []
        for f in poly:
            ids = []
            for r in f.residues:
                k = (int(r.resid), str(getattr(r, "icode", "") or ""))
                if k in seen:
                    return False  # copies share residue ids
                seen.add(k)
                ids.append(int(r.resid))
            if ids:
                ranges.append((min(ids), max(ids)))
        ranges.sort()
        for (_, hi), (lo, _) in zip(ranges, ranges[1:]):
            if not (1 <= lo - hi <= 25):  # broken bond vs. separate chain
                return False
        return True

    def _discover_virtual_segments(self) -> None:
        """Expose minority molecular species inside segid-coarse topologies.

        Many depositions pack membrane + solutes (ligands, cofactors, ions)
        + solvent under ONE segid; the classic one-instance-per-segment
        flow then only ever identifies the majority fragment class. Each
        unique minority fragment species is exposed as a virtual segment
        "seg__vN" (waters and tiny <=3-atom species skipped), so
        signatures, identification and verification process them.
        """
        self._virtual_fragments: dict = {}
        # every copy of each virtual species (frag0 above is the
        # representative); used for whole-molecule selectors (G9)
        self._virtual_members: dict = {}
        self._virtual_truncated: list[dict] = []
        for segment_name in list(getattr(self, "_segments", ())):
            selected = self._selected_cache.get(segment_name)
            if selected is None:  # A-13: compute once, reuse everywhere
                selected = self.universe.atoms[self.universe.atoms.segids == segment_name]
                self._selected_cache[segment_name] = selected
            try:
                fragments = self._seg_fragments(selected)
            except Exception:
                continue
            if not fragments or len(fragments) < 2:
                continue
            fragments = [f for f in fragments if len(set(f.atoms.segids)) == 1]
            if len(fragments) < 2:
                continue
            clusters: dict = {}
            for frag in fragments:
                clusters.setdefault(self._species_key(frag), []).append(frag)
            if len(clusters) < 2:
                continue
            # A-09: skip the representative-generating clusters (polymer
            # fragments when present, else the largest fragment's kind);
            # ligands/ions/waters now form their OWN virtual segments.
            poly = self._polymer_fragments(selected, segment_name)
            # W3.1-1: only the REPRESENTATIVE species is skipped — other
            # polymer species in the same segid (AMBER SYSTEM holds
            # protein + DNA of several species) become virtual segments
            # of their own instead of vanishing into the rep.
            if poly and len(poly) > 1 and self._are_broken_chain_pieces(poly):
                rep_pool = poly
            elif poly:
                # W3.1-1b: the representative is the UNION of the largest
                # polymer class (get_fragment); skip exactly that class's
                # species — the other class becomes virtual segments, so
                # a protein representative never swallows the DNA (M05's
                # second DNA strand vanished when only the single largest
                # MOLECULE was skipped).
                _bc = self._polymer_fragments_by_class(selected, segment_name)
                _cls = max(_bc, key=lambda c: sum(len(f.atoms) for f in _bc[c]))
                rep_pool = _bc[_cls]
            else:
                rep_pool = [max(fragments, key=lambda f: len(f.atoms))]
            rep_keys = {self._species_key(f) for f in rep_pool}
            rep_key = next(iter(rep_keys))  # kept for key-compat below
            n = 0
            vidx = 0
            # A-10: deterministic order so truncation is reproducible; dropped
            # species are RECORDED (universe/virtual_segments_truncated) instead
            # of vanishing silently past the cap.
            ordered = sorted(clusters.items(),
                             key=lambda kv: (-len(kv[1][0].atoms), repr(kv[0])))
            for key, members in ordered:
                if key in rep_keys:
                    continue
                tiny = len(members[0].atoms) <= 3
                if not tiny:
                    n += 1
                if not tiny and n > self._MAX_VIRTUAL_PER_SEGMENT:
                    cur = next(i for i, kv in enumerate(ordered) if kv[0] is key)
                    dropped = [kv for kv in ordered[cur:]
                               if kv[0] != rep_key and len(kv[1][0].atoms) > 3]
                    self._virtual_truncated.append({
                        "segment": segment_name,
                        "dropped_species": len(dropped),
                        "dropped_keys": [repr(kv[0]) for kv in dropped[:8]],
                    })
                    logger.warning(
                        "virtual_segments_truncated: segment %s dropped %d species past cap %d",
                        segment_name, len(dropped), self._MAX_VIRTUAL_PER_SEGMENT)
                    break
                vidx += 1
                vname = f"{segment_name}__v{vidx}"
                frag0 = members[0]
                self._virtual_fragments[vname] = frag0
                self._virtual_members[vname] = list(members)
                props = SegmentProperties(
                    atom_count_total=len(frag0.atoms),
                    atom_count_fragment=len(frag0.atoms),
                    bond_count_fragment=len(frag0.bonds) if hasattr(frag0, "bonds") else 0,
                    molecule_count=len(members),
                    residue_count=len(frag0.residues),
                )
                props.flags, na_meta = self._compute_flags(frag0, frag0)
                props.na_detection = na_meta["na_detection"]
                props.na_structural_promotions = na_meta["na_structural_promotions"]
                self._segment_properties[vname] = props
        if self._virtual_fragments:
            logger.info(
                "Virtual minority segments discovered: %d (e.g. %s)",
                len(self._virtual_fragments),
                sorted(self._virtual_fragments)[:4],
            )

    def get_segments(self) -> set[str]:
        """Return set of segment IDs, including virtual minority segments."""
        segs = self._segments.copy()
        segs |= set(getattr(self, "_virtual_fragments", {}).keys())
        return segs
    
    def _coordination_cut_enabled(self) -> bool:
        """W3.1 item 7 (B4): the free-ion coordination cut applies only
        to STRUCTURE-authored bonds — PDB/mmCIF loads, where CONECT
        records and distance guessing are the only bond sources. A
        topology-backed load (GROMACS/AMBER/CHARMM/LAMMPS: TPR, ITP/TOP,
        PRMTOP, PSF, LAMMPS data) carries parametrization-authored bonds:
        an MCPB-style heme has its Fe in a single-atom residue covalently
        bonded to the porphyrin N atoms (M14: six FE2P residues, 6 bonds
        each to LIG nitrogens) — cutting those bonds produced a Fe-free
        porphyrin plus a stray Fe ion. Unknown provenance keeps the W3
        behavior (the B4 pins ride on it)."""
        try:
            kind = self.decision.input_kind
        except Exception:
            return True
        if kind is None:
            return True
        return str(getattr(kind, "value", kind)) in ("pdb", "mmcif")

    def _seg_fragments(self, selected):
        """Connected components of the segment using ONLY bonds whose
        both endpoints lie in the segment (cross-segid coordination/glycan/
        disulfide bonds do not merge fragments with other segments).
        """
        import collections
        import numpy as _np
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        idx = selected.indices
        if len(idx) == 0:
            return []
        try:
            bidx = selected.bonds.indices
        except MDAnalysis.exceptions.NoDataError:
            raise
        if self._pseudo_mask is not None:
            # 2026-11-21 (mdval audit item 5): pseudo particles are no
            # fragment's atoms (bondless after repair, each would be a
            # one-"atom" species of its own); per-atom arrays below are
            # read from the remaining atoms
            keep = ~self._pseudo_mask[idx]
            if not keep.all():
                idx = idx[keep]
                if len(idx) == 0:
                    return []
                selected = self.universe.atoms[idx]
        pos = {int(i): k for k, i in enumerate(idx)}
        # B4 (BH-002): metal/ion coordination edges (a CONECT-authored
        # Na..GLN-OE1 / Na..HOH) are NOT covalent chain material — cutting
        # them from the SEGMENTATION graph lets the ion be its own
        # segment instead of being absorbed into the chain (P10/S02 Na,
        # P04/S20 Ca). Universe bonds are untouched (export/mmCIF keeps
        # them), same treatment as A2's cross-segment bonds.
        try:
            elems = [str(e or "").strip().upper() for e in selected.elements]
        except MDAnalysis.exceptions.NoDataError:
            elems = [""] * len(idx)
        # B4 (BH-002): a coordination edge is cut only when the metal
        # endpoint is a FREE ion (single-atom residue). Metals inside a
        # multi-atom residue (heme Fe, [Fe-S] clusters) stay bonded —
        # their bonds define the cofactor species, they are not free ion
        # absorption.
        res_sizes: collections.Counter | None = None
        try:
            res_sizes = collections.Counter(
                int(r) for r in selected.resindices)
        except MDAnalysis.exceptions.NoDataError:
            res_sizes = None

        def _free_metal(k: int) -> bool:
            ea = elems[k] if k < len(elems) else ""
            if ea not in _COORDINATION_METALS:
                return False
            if res_sizes is None:
                return False
            return res_sizes.get(int(selected.resindices[k]), 2) == 1

        cut_coordination = self._coordination_cut_enabled()
        rows, cols = [], []
        for a, b in bidx:
            ka = pos.get(int(a)); kb = pos.get(int(b))
            if ka is None or kb is None:
                continue
            if cut_coordination and _free_metal(ka) != _free_metal(kb):
                continue  # coordination cut: free ion <-> non-ion
            rows.append(ka); cols.append(kb)
        n = len(idx)
        g = coo_matrix((_np.ones(len(rows)), (rows, cols)), shape=(n, n))
        nc, lab = connected_components(g, directed=False)
        groups = {}
        for k, l in enumerate(lab):
            groups.setdefault(int(l), []).append(int(idx[k]))
        out = [self.universe.atoms[_np.array(v, dtype=_np.int64)] for v in groups.values()]
        out.sort(key=lambda f: int(f.indices[0]))
        return out

    def _polymer_fragments(self, selected: AtomGroup, seg: str) -> list:
        """A-09 (red-team 3.6): fragments that are polymer by resname content.

        A fragment counts as polymer when >=50% of its atoms carry residues
        from the protein/NA tables. Covalently attached ligands ride along
        inside the same fragment (bond graph), non-covalent species stay in
        their own fragments — which is exactly what the old whole-segment
        representative got wrong (it swept ions/waters/ligands INTO both the
        composition and the copy number).
        """
        try:
            fragments = self._seg_fragments(selected)
        except MDAnalysis.exceptions.NoDataError:
            return []
        out = []
        monomers = []
        for f in fragments:
            if len(set(f.atoms.segids)) != 1 or f.atoms.segids[0] != seg:
                continue
            total = 0
            poly = 0
            try:
                residues = list(f.residues)
            except Exception:
                continue
            # one WHOLE residue is a monomer, never a chain: a free amino
            # acid (DCY/ARG/TRP ligands, 261 curated g1 compounds) is all
            # table resnames, so it passed as polymer and the class-union
            # representative swallowed it like the nucleotides below. A
            # residue PIECE cut off by a missed bond (2150: 4 atoms of a
            # chain MET) still belongs to its chain.
            whole_monomer = (len(residues) == 1
                             and len(residues[0].atoms) == len(f.atoms))
            # the sugar-phosphate signal admits CHAINS only: free nucleotides
            # (ATP, NAD, FAD, CoA) carry the same atom names but no 3'->5'
            # link (g1: 901 deposits had their nucleotide ligand unioned into
            # the protein representative and never identified)
            linked = None
            for res in residues:
                try:
                    rn = str(res.resname or "").strip().upper()
                except MDAnalysis.exceptions.NoDataError:
                    # universes carrying neither resname nor name attrs (raw
                    # LAMMPS data loads) — residue cannot be table-polymer
                    continue
                # B4 (BH-002): MDAnalysis Residue.atoms spans the WHOLE
                # residue — a coordination CONECT (Na..GLN-OE1) made a
                # 1-of-9-atom GLN count as 9 polymer atoms and absorbed
                # the ion cluster into the chain. Count only atoms that
                # are actually IN this fragment.
                present = res.atoms.intersection(f.atoms)
                n = len(present)
                if n == 0:
                    continue
                try:
                    names = list(present.names)
                except MDAnalysis.exceptions.NoDataError:
                    continue
                total += n
                if (rn in KNOWN_RESIDUE_CODES or rn in KNOWN_NUCLEIC_ACIDS_CODES
                        or normalize_nucleic_resname(rn) is not None):
                    poly += n
                elif residue_has_sugar_phosphate(names):
                    # modified/terminal nucleics the closed tables miss (ENAR
                    # tier-2 signal) — the chain stays polymer even when only
                    # its base atoms happen to carry table resnames
                    if linked is None:
                        linked = has_cross_residue_phosphodiester(f)
                    if linked:
                        poly += n
            if total and poly / total >= 0.5:
                (monomers if whole_monomer else out).append(f)
        if monomers and out:
            out += [m for m in monomers if self._bonded_to_chain(m, out)]
            out.sort(key=lambda f: int(f.indices[0]))
        return out

    # heavy-atom contact below which a lone residue is a chain residue whose
    # bond the topology/guesser missed (4659: an ACE cap at 1.34 A), not a
    # ligand — free amino-acid ligands sit >= 2.44 A from the chain (g1 probe)
    _MISSED_BOND_A = 2.0

    def _bonded_to_chain(self, monomer: AtomGroup, chains: list) -> bool:
        try:
            import numpy as _np
            from scipy.spatial import cKDTree

            def _heavy(ag):
                try:
                    keep = [str(e).strip().upper() not in ("H", "D")
                            for e in ag.elements]
                except MDAnalysis.exceptions.NoDataError:
                    keep = [not str(n).strip().upper().startswith("H")
                            for n in ag.names]
                sub = ag[_np.array(keep, dtype=bool)]
                return sub if len(sub) else ag

            tree = cKDTree(_heavy(sum(chains[1:], chains[0])).positions)
            d, _ = tree.query(_heavy(monomer).positions, k=1)
            return bool(len(d)) and float(d.min()) <= self._MISSED_BOND_A
        except Exception:
            return False

    def _polymer_fragments_by_class(self, selected: AtomGroup,
                                    seg: str) -> dict[str, list]:
        """W3.1-1b: polymer fragments of a segment grouped by class
        ('protein' | 'nucleic'). Membership follows the bond graph —
        fragments are connected components, so both strands of a duplex,
        strand copies and covalently attached partners ride with their
        chain; a fragment's class is its dominant atom content."""

        def _fclass(f) -> str:
            prot = nuc = 0
            try:
                residues = list(f.residues)
            except Exception:
                residues = []
            for r in residues:
                try:
                    rn = str(r.resname or "").strip().upper()
                except Exception:
                    continue
                present = r.atoms.intersection(f.atoms)
                n = len(present)
                if not n:
                    continue
                if rn in KNOWN_RESIDUE_CODES:
                    prot += n
                elif (rn in KNOWN_NUCLEIC_ACIDS_CODES
                      or normalize_nucleic_resname(rn)
                      or residue_has_sugar_phosphate(list(present.names))):
                    # sugar-phosphate residues reach here only on linked
                    # chains (_polymer_fragments); never default them to protein
                    nuc += n
            return "nucleic" if nuc > prot else "protein"

        out: dict[str, list] = {}
        for f in self._polymer_fragments(selected, seg):
            out.setdefault(_fclass(f), []).append(f)
        return out

    def get_fragment(self, segment_name: str) -> AtomGroup:
        """Get the representative fragment for a segment.
        
        For polymer segments with broken bond topologies (e.g., partial CONECT records),
        returns the full segment instead of a tiny fragment.
        
        Args:
            segment_name: The segment ID.
            
        Returns:
            The representative AtomGroup (largest fragment or full segment for polymers).
        """
        if segment_name in self._rep_cache:  # A-13: computed once per segment
            return self._rep_cache[segment_name]
        virtual = getattr(self, "_virtual_fragments", {})
        if segment_name in virtual:
            return virtual[segment_name]

        if segment_name not in self._segments:
            raise KeyError(f"Segment '{segment_name}' not found")

        selected = self._selected_cache.get(segment_name)
        if selected is None:
            selected = self.universe.atoms[self.universe.atoms.segids == segment_name]
            self._selected_cache[segment_name] = selected
        
        try:
            fragments = self._seg_fragments(selected)
        except MDAnalysis.exceptions.NoDataError:
            fragments = []
        
        if not fragments:
            # fallback when no bonds (2026-11-21, mdval audit item 5:
            # without pseudo particles)
            rep = self._chem_atoms(selected)
            self._rep_cache[segment_name] = rep
            return rep
        
        # Get largest fragment
        largest = max(fragments, key=lambda f: len(f.atoms))

        # F2 (BH-037) / W3.1-1: union ONLY pieces of ONE broken chain
        # (the bond guesser misses long bonds in low-quality geometry).
        # Identical species keys = copies; different species = distinct
        # molecules — never unioned (W3 regression: M01/M05/M07 AMBER
        # SYSTEM collapse; F08/F09 homo-oligomers forced to copies=1).
        poly = self._polymer_fragments(selected, segment_name)
        if len(poly) > 1 and self._are_broken_chain_pieces(poly):
            import numpy as _np
            idx = _np.array(sorted({int(i) for f in poly for i in f.atoms.indices}), dtype=_np.int64)
            rep = self.universe.atoms[idx]
            self._rep_cache[segment_name] = rep
            self._chain_union = getattr(self, '_chain_union', set())
            self._chain_union.add(segment_name)
            return rep

        if poly:
            # W3.1-1b: union per polymer CLASS (protein | nucleic).
            # Membership follows the BOND GRAPH: fragments are connected
            # components, so both strands of a duplex, strand copies and
            # covalently attached partners ride with their chain (A-09).
            # The representative is the union of the LARGEST class only —
            # never protein+nucleic (the M01/M05/M07 SYSTEM-segid
            # collapse); the other class is covered by virtual segments
            # (W3.1-1's _discover_virtual_segments, nothing dropped).
            by_class = self._polymer_fragments_by_class(selected, segment_name)
            cls = max(by_class,
                      key=lambda c: sum(len(f.atoms) for f in by_class[c]))
            import numpy as _np
            idx = _np.array(sorted({int(i) for f in by_class[cls]
                                    for i in f.atoms.indices}),
                            dtype=_np.int64)
            rep = self.universe.atoms[idx]
            self._rep_cache[segment_name] = rep
            return rep

        # If largest fragment is most of the segment, return it
        chem = self._chem_atoms(selected)
        if len(largest.atoms) >= len(chem.atoms) * 0.8:
            self._rep_cache[segment_name] = largest
            return largest

        # If this is a polymer segment, return full segment (broken bonds case)
        if self._is_polymer_segment(selected):
            self._rep_cache[segment_name] = chem
            return chem

        # Otherwise return largest fragment (small molecule case)
        self._rep_cache[segment_name] = largest
        return largest
    
    def get_segment_properties(self, segment_name: str) -> SegmentProperties:
        """Get properties for a segment."""
        if segment_name not in self._segment_properties:
            raise KeyError(f"Segment '{segment_name}' not found")
        return self._segment_properties[segment_name]
    
    def get_parameter(self, kind: UniverseParameter) -> int:
        """Get a universe-level parameter."""
        match kind:
            case UniverseParameter.ATOM_COUNT:
                return int(self.universe.atoms.n_atoms)
            case UniverseParameter.RESIDUE_COUNT:
                return int(self.universe.atoms.n_residues)
            case UniverseParameter.SEGMENT_COUNT:
                return int(self.universe.atoms.n_segments)
            case UniverseParameter.FRAGMENT_COUNT:
                try:
                    return int(self.universe.atoms.n_fragments)
                except Exception:
                    return 0
            case _:
                raise ValueError(f"Unknown parameter: {kind}")
    
    # --- segment typing (v3.140 rewrite; V-36) ------------------------------
    # Flat decision list — replaces a nested-if that had an unreachable-branch
    # blind spot: molecules with C>10, O>4 but C/O outside (1,3) matched the
    # OUTER if and fell through every branch as UNKNOWN (real phospholipids and
    # cardiolipins live at C/O ~ 4.5-5: TOCL2 81/17=4.76, POPE 39/8=4.88 in the
    # PE_CL regression run a5b785cc/b4813beb).
    #
    # Order (first hit wins):
    #   1. protein/nucleic flags   2. monoatomic ion
    #   3. water (resname table, else structural 1O+2H)
    #   4. lipid resname knowledge (forcefield_maps ground truth)
    #   5. composition bands: legacy glycerol lipid band (1,C/O,3), phospholipid
    #      band (P>0, 2.5<=C/O<=12), sugar band (no P, C/O>2)
    #   6. small molecule           7. UNKNOWN (never silently guessed)
    @staticmethod
    def _pseudo_atom_indices(atoms) -> set[int]:
        """v3.143 (A-11/B-13): virtual sites / massless particles (TIP4P MW,
        EPW, LP*, Drude) are not chemistry. Excluded from composition, water
        atom counts and element-completeness so four-site water is H2O, not
        H2O2 'hydrogen peroxide'. Masses are the robust signal; when absent,
        nothing is excluded (status quo ante)."""
        try:
            masses = atoms.masses
        except Exception:
            return set()
        try:
            return {i for i, m in enumerate(masses) if float(m) < 0.5}
        except Exception:
            return set()

    @staticmethod
    def _real_composition(atoms) -> tuple[dict, int]:
        """Element composition + atom count over REAL (non-pseudo) atoms."""
        composition: dict = {}
        real = 0
        pseudo = LoadedUniverse._pseudo_atom_indices(atoms)
        elements = getattr(atoms, "elements", None)
        try:
            n = len(atoms)
        except TypeError:  # duck-typed fixtures carry only .elements
            n = len(elements) if elements is not None else 0
        for i in range(n):
            if i in pseudo:
                continue
            real += 1
            elem = elements[i] if elements is not None else ""
            if elem:
                composition[elem] = composition.get(elem, 0) + 1
        return composition, real

    @staticmethod
    def _classify_cg_molecule_type(composition, resnames, fragment) -> MoleculeType | None:
        """2026-11-21 (mdval audit item 8b): bead-name typing for
        coarse-grained molecules (no elements, so composition is empty).
        None hands over to the generic rules (resname tables)."""
        if composition:
            return None  # an atomistic molecule inside a CG system
        try:
            names = {str(n).strip().upper() for n in fragment.atoms.names}
        except Exception:
            names = set()
        try:
            n_atoms = len(fragment.atoms)
        except TypeError:
            n_atoms = len(names)
        if (resnames and resnames <= (CG_WATER_RESNAMES | WATER_RESNAMES)
                and names and names <= CG_WATER_BEADS and n_atoms <= 4):
            return MoleculeType.WATER
        if n_atoms == 1 and (resnames & CG_ION_RESNAMES or names & CG_ION_RESNAMES):
            return MoleculeType.ION
        if resnames & (LIPID_RESNAMES | CG_LIPID_RESNAMES):
            return MoleculeType.LIPID
        return None

    @staticmethod
    def _classify_molecule_type(props, fragment, coarse_grained: bool = False) -> MoleculeType:
        if props.flags.get(SegmentProperty.IS_PROTEIN.value):
            return MoleculeType.PROTEIN
        if props.flags.get(SegmentProperty.IS_NUCLEIC.value):
            return MoleculeType.NUCLEIC

        # v3.143 (A-11/B-13): pseudo atoms out of composition and counts —
        # a TIP4P water (O,H,H + massless MW) is 3 real atoms and H2O.
        composition, real_atom_count = LoadedUniverse._real_composition(fragment.atoms)
        try:
            resnames = {str(rn).upper() for rn in fragment.residues.resnames}
        except Exception:
            resnames = set()

        if coarse_grained:
            cg_type = LoadedUniverse._classify_cg_molecule_type(
                composition, resnames, fragment)
            if cg_type is not None:
                return cg_type

        # bughunt BH-001: water by RESIDUE, independent of bonds and atom
        # count. Crystallographic waters carry only their O (H not resolved),
        # so the old atom_count==1 -> ION rule fired FIRST and every RCSB
        # water became "ELEMENT O" at confidence 100. A water-named residue
        # with exactly one O and at most two H/D is water, period.
        if (resnames & WATER_RESNAMES
                and set(composition) <= {"O", "H", "D"}
                and composition.get("O", 0) == 1
                and composition.get("H", 0) + composition.get("D", 0) <= 2):
            return MoleculeType.WATER

        # bughunt BH-001: a single atom is an ION only for allowlisted
        # elements (metals, halides, noble gases). A lone C/O/N/P atom is a
        # broken fragment (missing bonds or residue table), not an ion — it
        # falls through to UNKNOWN and emits no ELEMENT identity.
        if props.atom_count_fragment == 1:
            try:
                elem = str(fragment.atoms.elements[0]).strip().upper()
            except Exception:
                elem = ""
            if not elem and not coarse_grained:
                # no elements attribute (raw fixtures / pre-repair
                # universes): fall back to the atom NAME — repair
                # normally guesses elements before classification.
                # 2026-11-21 (mdval audit item 8b): never in coarse-grained
                # systems — a bead name is not an element (Martini water
                # "W" became tungsten, typed ion).
                try:
                    name = str(fragment.atoms.names[0]).strip().upper()
                    if 1 <= len(name) <= 2 and name.isalpha():
                        elem = name
                except Exception:
                    pass
            if elem and elem in _SINGLE_ATOM_ION_ELEMENTS:
                return MoleculeType.ION

        # 3. Water (composition rule, any residue name)
        if real_atom_count == 3 and (
            resnames & WATER_RESNAMES
            or (composition.get("O", 0) == 1 and composition.get("H", 0) == 2
                and composition.get("C", 0) == 0)
        ):
            return MoleculeType.WATER

        # 4. Lipid nomenclature beats composition heuristics when known
        # 2026-11-21 (mdval audit item 4): ... when the atoms can be a lipid
        # (>= 10 carbons, or no elements at all): "PI" is also the CCD
        # phosphate ion, and a C2H5 fragment of a PBC-broken POPC got the
        # whole lipid's shorthand.
        if resnames & LIPID_RESNAMES and (not composition or composition.get("C", 0) >= 10):
            return MoleculeType.LIPID
        # GitHub #16: DAG/TAG/cholesteryl-ester names, only when the atoms
        # are exactly the named species (DOG is also CCD 2-deoxyglucose,
        # CHARMM TRIP tricosanoic acid) — never a bare-name verdict.
        if (len(resnames) == 1
                and neutral_glycerolipid_shorthand(next(iter(resnames)), composition)):
            return MoleculeType.LIPID
        # 2026-11-21 (mdval audit item 4): AMBER Lipid14/17/21 split one lipid
        # into a head residue and tail residues (PC + PA + OL)
        if (resnames and resnames <= (LIPID21_HEADS | LIPID21_TAILS)
                and resnames & LIPID21_HEADS and resnames & LIPID21_TAILS
                and composition.get("C", 0) >= 10):
            return MoleculeType.LIPID

        # 4b. (wave-2 item 8a) glycan NOMENCLATURE before the composition
        # bands: a glycan polymer (>= 50% carbohydrate residue names) must
        # not be claimed by the O-rich lipid band. Names only — the
        # aborted composition-based sugar band provably misclassified
        # mid-range non-P molecules (rejected PR-#1 direction), so the
        # verdict comes from the forcefield/CCD resname tables alone.
        # (local import: signatures/__init__ -> base -> loader is circular
        # at module level; forcefield_maps itself is pure data)
        from ..signatures.forcefield_maps import GLYCAN_RESNAMES, GUARDED_GLYCAN_RESNAMES
        try:
            residue_names = [str(rn).upper() for rn in fragment.residues.resnames]
        except Exception:
            residue_names = []
        if residue_names:
            glycan_hits = sum(1 for rn in residue_names if rn in GLYCAN_RESNAMES)
            # 2026-11-29 (g2 audit): truncated CHARMM names (BGL, AMA, ...)
            # and the CHARMM36 names added then (AGLCNA, ...; forcefield_maps)
            # only in a glycan-shaped fragment: several residues, no
            # phosphorus (lipid A), C/O <= 2 (hexoses 1, NeuAc 1.2)
            c_n, o_n = composition.get("C", 0), composition.get("O", 0)
            if len(residue_names) >= 2 and not composition.get("P") and c_n and o_n and c_n <= 2 * o_n:
                glycan_hits += sum(1 for rn in residue_names
                                   if rn in GUARDED_GLYCAN_RESNAMES and rn not in GLYCAN_RESNAMES)
            if glycan_hits * 2 >= len(residue_names):
                return MoleculeType.CARBOHYDRATE

        # 5. Composition bands (flat; every branch yields a verdict or falls
        #    through — no unreachable elif chain)
        c_cnt = composition.get("C", 0)
        o_cnt = composition.get("O", 0)
        if c_cnt > 10 and o_cnt > 4:
            ratio = c_cnt / o_cnt
            # 2026-12-07 (deposit 6468): no lipid is as O-rich as a sugar;
            # without phosphorus, C/O <= 1.5 (hexoses 1.0, sucrose and
            # trehalose 1.09, cyclodextrins 1.2, NeuAc 1.22) falls through
            # to small molecule. A single RCD residue (gamma-cyclodextrin,
            # C48H80O40) was typed lipid here.
            sugar_like = not composition.get("P") and ratio <= 1.5
            if 1.0 < ratio < 3.0 and not sugar_like:
                return MoleculeType.LIPID          # O-rich band (legacy parity; see note)
            if composition.get("P", 0) > 0 and 2.5 <= ratio <= 12.0:
                return MoleculeType.LIPID          # phospho/cardiolipin band
        # NOTE: no carbohydrate band here. The legacy `c>5, o>4, ratio>2` band
        # is provably unreachable (o>=5 AND c>2*o forces c>10, which the band
        # above always matches first) — it was dead code whose flat reform
        # would newly misclassify mid-range non-P molecules as sugar.
        # MoleculeType.CARBOHYDRATE remains reserved for future resname-table
        # typing; the O-rich band above keeping sysugars-dubious verdicts is a
        # documented legacy quirk, not an endorsement (never-wrong doctrine).

        # 6./7.
        if props.atom_count_fragment > 1:
            return MoleculeType.SMALL_MOLECULE
        return MoleculeType.UNKNOWN

    def extract_molecule_instance(self, segment_name: str) -> MoleculeInstance:
        """Extract a MoleculeInstance from a segment."""
        fragment = self.get_fragment(segment_name)
        props = self.get_segment_properties(segment_name)

        coarse_grained = self.is_coarse_grained()
        mtype = self._classify_molecule_type(props, fragment, coarse_grained=coarse_grained)

        # Element composition (recorded on the instance regardless of type)
        # v3.143 (A-11/B-13): pseudo/virtual-site atoms excluded.
        composition, _real_n = self._real_composition(fragment.atoms)
        
        # resname-less engines (LAMMPS .data) carry no residue nomenclature:
        # degrade to UNK per residue instead of crashing (NoDataError from
        # MDAnalysis __getattr__); downstream catalog then contains no
        # resname-driven identifications — valid empty-catalog semantic.
        try:
            resnames = list(fragment.residues.resnames)
        except Exception:  # NoDataError in MDAnalysis 2.x
            resnames = ["UNK"] * len(fragment.residues)

        return MoleculeInstance(
            instance_id=f"mol_{segment_name}",
            atom_indices=list(fragment.atoms.indices),
            residue_indices=list(range(len(fragment.residues))),
            segment_ids=[segment_name],
            chain_ids=list(set(fragment.atoms.segids)),
            resids=list(fragment.residues.resids),
            resnames=resnames,
            molecule_type=mtype,
            copy_number=props.molecule_count,
            atom_count=props.atom_count_fragment,
            element_composition=composition,
            provenance=self._coarse_grained_provenance(composition, resnames),
        )

    def is_coarse_grained(self) -> bool:
        """2026-11-21 (mdval audit item 8b): the repair step's run-level
        verdict (elements were left blank for a coarse-grained topology)."""
        report = getattr(self, "repair_report", None)
        return bool(getattr(report, "coarse_grained", False)
                    or getattr(report, "elements_source", "") == "coarse_grained_blank")

    def _coarse_grained_provenance(self, composition, resnames) -> dict:
        """2026-11-21 (mdval audit item 8b): per-molecule coarse-grained
        verdict — a CG run's molecule whose atoms carry no element (beads).
        {"coarse_grained": {"model", "residue", "by_name"?}}; by_name is the
        Martini name's all-atom parent (never verified, shown as by name)."""
        if composition or not self.is_coarse_grained():
            return {}
        model = getattr(self.repair_report, "coarse_grained_model", "") or ""
        names = sorted({str(r).strip() for r in resnames if str(r).strip()})
        residue = names[0] if len(names) == 1 else ""
        verdict: dict = {"model": model, "residue": residue}
        if residue and model == "Martini":
            shorthand = MARTINI_SHORTHAND.get(residue.upper())
            if shorthand:
                verdict["by_name"] = shorthand
        return {"coarse_grained": verdict}

    def get_segment_all_atoms(self, segment_name: str) -> AtomGroup:
        """Every atom of a segment across ALL its copies (G9 selectors).

        get_fragment() is one representative copy; colouring a molecule by
        confidence must reach all of them (145 POPC copies, 62 crystal
        waters). A virtual segment is the union of its species' copies; a
        real segment is its segid minus the atoms of its virtual siblings.
        """
        import numpy as _np

        members = getattr(self, "_virtual_members", {}).get(segment_name)
        if members is not None:
            idx = _np.array(sorted({int(i) for m in members for i in m.atoms.indices}),
                            dtype=_np.int64)
            return self.universe.atoms[idx]
        if segment_name not in self._segments:
            raise KeyError(f"Segment '{segment_name}' not found")
        selected = self._selected_cache.get(segment_name)
        if selected is None:
            selected = self.universe.atoms[self.universe.atoms.segids == segment_name]
            self._selected_cache[segment_name] = selected
        prefix = f"{segment_name}__v"
        taken = {int(i) for name, ms in getattr(self, "_virtual_members", {}).items()
                 if name.startswith(prefix) for m in ms for i in m.atoms.indices}
        if not taken:
            return selected
        keep = _np.array([i for i in selected.indices if int(i) not in taken], dtype=_np.int64)
        return self.universe.atoms[keep]

    def extract_all_molecule_instances(self) -> list[MoleculeInstance]:
        """Extract MoleculeInstance for all segments. Consolidated on
        get_segments() (wave-2 item 10a) — one enumeration path; the
        method stays as the batch convenience used by the loader tests."""
        return [self.extract_molecule_instance(seg) for seg in sorted(self.get_segments())]

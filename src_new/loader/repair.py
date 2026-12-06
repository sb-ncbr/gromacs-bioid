from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import MDAnalysis
import numpy as np
from MDAnalysis import Universe
from MDAnalysis.guesser.default_guesser import DefaultGuesser

from ..config.loader import RunConfig
from ..constants import KNOWN_RESIDUE_CODES
from ..molecules.nucleic_acid import normalize_nucleic_resname
from .repair_constants import ATOMTABLE_ELEMENTS_MASSES, ATOMTABLE_ELEMENT_MASS_CONFIDENCE_THRESHOLD

# --- wave-2 item 5 (GitHub #2): element guessing order + ion residue names --
# CHARMM / AMBER / GROMACS single-atom ion RESIDUE names. These are only
# consulted for single-atom residues (an ion floating in solvent), so a ligand
# carbon legitimately named "CD" can never be hit by 'CD': 'Cd'.
_ION_RESNAME_ELEMENTS = {
    # CHARMM
    'SOD': 'Na', 'POT': 'K', 'CLA': 'Cl', 'CAL': 'Ca', 'CES': 'Cs',
    'RUB': 'Rb', 'LIT': 'Li',
    # AMBER style (charged suffix)
    'NA+': 'Na', 'CL-': 'Cl', 'K+': 'K', 'BR-': 'Br', 'I-': 'I',
    'CS+': 'Cs', 'RB+': 'Rb', 'MG+': 'Mg', 'CA+': 'Ca', 'ZN+': 'Zn',
    # AMBER style (halide suffix)
    'NAI': 'Na', 'CLI': 'Cl', 'KI': 'K', 'BRI': 'Br',
    # GROMACS / common bare ion resnames (single-atom residues only)
    'ZN': 'Zn', 'ZN1': 'Zn', 'ZN2': 'Zn', 'MG': 'Mg', 'CA': 'Ca',
    'K': 'K', 'NA': 'Na', 'CL': 'Cl', 'BR': 'Br', 'IOD': 'I',
    'FE': 'Fe', 'FE1': 'Fe', 'FE2': 'Fe',
    'MN': 'Mn', 'MN3': 'Mn', 'CU': 'Cu', 'CU1': 'Cu',
    'NI': 'Ni', 'NI2': 'Ni', 'CO': 'Co', 'CD': 'Cd', 'HG': 'Hg',
    'PB': 'Pb', 'AG': 'Ag', 'AU': 'Au',
}

# W3 A3 (BH-038/BH-045): element symbols that may come from a multi-atom
# residue's atom NAME only when the name IS the symbol (plus optional
# digits/prime), e.g. CL, CL1, BR2, FE, FE1. Deliberately EXCLUDED
# (ambiguous with organic names): CA, CD, CE, NA, NB, NE, HG, HO, OS, PO,
# SC, CO (B12 cobalt is collateral; topology mass rescues it).
EXACT_NAME_ELEMENTS = {"CL": "Cl", "BR": "Br", "FE": "Fe", "ZN": "Zn",
                       "MG": "Mg", "MN": "Mn", "CU": "Cu", "NI": "Ni",
                       "SE": "Se"}
_EXACT_NAME_RE = re.compile(r"^(CL|BR|FE|ZN|MG|MN|CU|NI|SE)\d*['*]?$")
# Organic first letters: after any leading digits, this first letter IS
# the element on element-less atomistic inputs.
_ORGANIC_FIRST = set("CNOSPHFI")
# Martini/coarse-grained bead names for CG detection.
_MARTINI_NAMES = {"BB", "SC1", "SC2", "SC3", "SC4", "SC5", "PO4", "NC3",
                  "NH3", "CNO", "GL1", "GL2", "ROH", "W", "WF", "PW",
                  "BAS", "TP1", "C1", "R1",
                  # 2026-11-21 (mdval audit item 8b): polarizable / big
                  # water beads, sphingosine/sterol/PIP head beads
                  # (not C2/C3/P1: atomistic ligand names)
                  "WP", "WM", "BW", "AM1", "AM2", "R2", "R3", "R4", "R5",
                  "T1A", "T2A", "NA+", "CL-"}
# 2026-11-21 (mdval audit item 8b): Martini lipid tail beads C1A..C5B /
# D2A..D4B (zenodo/10612097: a Martini membrane in polarizable water, only
# 30% of its names were in the set above, so its beads became C/N/P atoms)
_MARTINI_TAIL_RE = re.compile(r"^[CD][1-6][A-D]$")


def _is_martini_name(name) -> bool:
    nm = str(name).strip().upper()
    return nm in _MARTINI_NAMES or bool(_MARTINI_TAIL_RE.match(nm))

# Mass-match tolerance: force-field masses are isotope/rounding variants of
# the table (Cl 35.45 vs 35.453); anything further away is not a mass match.
_MASS_MATCH_TOLERANCE = 0.5


def _element_from_mass(mass: float) -> str | None:
    """Nearest element by mass (wave-2 item 5): unambiguous for Cl/C, Na/N
    and Ca/C — Ca (40.078) beats K (39.098) by ~1 u, so accurate force-field
    masses resolve correctly."""
    best, best_delta = None, None
    for elem, elem_mass in ATOMTABLE_ELEMENTS_MASSES.items():
        delta = abs(mass - elem_mass)
        if best_delta is None or delta < best_delta:
            best, best_delta = elem, delta
    if best is not None and best_delta <= _MASS_MATCH_TOLERANCE:
        return best
    return None


def _mass_candidates(mass: float) -> list[str]:
    """W3.1-2: element candidates allowing united-atom masses
    (``m ≈ M(E) + k·1.008``) and HMR heavy atoms (``−2.016`` per
    repartitioned hydrogen). Plain force-field masses match at k=0.
    Returns candidate symbols sorted by closeness."""
    out = []
    for elem, m0 in ATOMTABLE_ELEMENTS_MASSES.items():
        for k in range(-8, 5):
            if abs(mass - (m0 + k * 1.008)) <= _MASS_MATCH_TOLERANCE:
                out.append((elem, abs(mass - (m0 + k * 1.008))))
                break
    out.sort(key=lambda t: t[1])
    return [e for e, _ in out]


def _element_from_mass_name(mass: float, name: str | None) -> str | None:
    """HMR/united-atom-aware mass match with the atom NAME's leading
    letter as the tie-breaker between candidates (AMBER Trp 'NE1' at
    HMR mass 11.99 is N, not C). Only the LEADING letter is used —
    two-letter prefixes would collide with elements (HE1->He, NE2->Ne,
    the audit's `never-from-name` class)."""
    cands = _mass_candidates(mass)
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    if name:
        stripped = str(name).upper().strip().lstrip("0123456789")
        one = stripped[:1].capitalize()
        if one in cands:
            return one
    return cands[0]


# W3.1-2: atom TYPE to element decodes only exact ion-style types —
# never substrings (amber aromatic nitrogen 'NA'/'NB' is not sodium;
# OPLS 'opls_135' is not oxygen).
_EXACT_TYPE_IONS = {
    "NA": "Na", "NA+": "Na", "SOD": "Na",
    "K": "K", "K+": "K", "POT": "K",
    "CL": "Cl", "CL-": "Cl", "CLA": "Cl",
    "ZN": "Zn", "ZN2": "Zn", "MG": "Mg", "MG2": "Mg",
    "CA": "Ca", "CAL": "Ca", "FE": "Fe", "FE2": "Fe",
    "CU": "Cu", "MN": "Mn", "LI": "Li", "RB": "Rb", "CS": "Cs",
}


# 2026-11-21 (mdval audit item 5): elements a NAME prefix may never yield —
# the transuranics. Drude ion 'DSOD' in a two-atom SOD residue went
# through the two-letter rule to 'Ds' (darmstadtium); no simulation atom is
# one of these unless its topology mass says so (the mass rules still can).
_NEVER_FROM_NAME = frozenset({
    "Np", "Pu", "Am", "Cm", "Bk", "Cf", "Es", "Fm", "Md", "No", "Lr",
    "Rf", "Db", "Sg", "Bh", "Hs", "Mt", "Ds", "Rg", "Cn", "Nh", "Fl",
    "Mc", "Lv", "Ts", "Og"})

# 2026-11-21 (mdval audit item 5): pseudo particles — Drude oscillators,
# lone pairs, virtual sites — are force-field devices, not atoms. CHARMM
# Drude inputs (zenodo 7916287/7932361) gave every POPC 60 of them
# (DC21.., LPOA..) and SWM4 water OM + DOH2; their blank elements broke
# every RDKit signature ("Element '' not found"). They stay in the
# universe (exports, atom indices) but leave the chemistry: elements and
# masses are never guessed for them, their bonds are dropped and the
# facade keeps them out of fragments and compositions.
PSEUDO_MASS_MAX = 0.5
# name prefixes of virtual sites / lone pairs (same as the element guard)
_PSEUDO_NAME_PREFIXES = ("MW", "EPW", "EP", "LP", "DP", "VS", "DUM")
# the SWM4/TIP4P-style massless M site, only inside a water residue (a
# ligand oxygen may legitimately be called OM)
_PSEUDO_WATER_SITE_NAMES = frozenset({"OM"})
_PSEUDO_WATER_RESNAMES = frozenset({"SWM4", "SWM6", "TIP4", "TIP5"})
# a Drude particle sits on its parent (D + parent name), displaced by
# ~0.1 A; no covalent bond is shorter than ~0.7 A
_DRUDE_PARENT_MAX_A = 0.5


def is_pseudo_particle(mass, element) -> bool:
    """2026-11-21 (mdval audit item 5): the shared post-repair predicate.
    Whatever find_pseudo_particles identified leaves repair with mass < 0.5
    and no element (_detach_pseudo_particles); the RDKit builders
    (_perceive_cache.real_atoms, net charge, cut counts) test atoms by it."""
    try:
        return float(mass) < PSEUDO_MASS_MAX and not str(element or "").strip()
    except (TypeError, ValueError):
        return False


def _masses_trusted(u) -> bool:
    """Masses come from the topology, not from MDAnalysis' name guesser."""
    attr = getattr(u._topology, 'masses', None)
    return bool(attr is not None and not getattr(attr, 'is_guessed', False))


def find_pseudo_particles(u) -> list[int]:
    """2026-11-21 (mdval audit item 5): universe indices of pseudo particles.

    With topology masses: mass < 0.5 (Drude 0.4, lone pairs and virtual
    sites 0) — and a real mass makes an atom real whatever its name. A
    topology whose masses are mostly zero carries no mass information; the
    name rules decide then, as they do for PDB-only loads: type DRUD*,
    names MW/EP/LP/DP/VS/DUM*, OM inside a water residue, and D<name of an
    atom in the same residue> within 0.5 A of it (PDB names are cut to four
    characters: DC210 -> DC21 sits on C210)."""
    import numpy as np
    from ..molecules.instances import WATER_RESNAMES

    n = u.atoms.n_atoms
    if n == 0:
        return []
    masses = None
    if _masses_trusted(u):
        try:
            masses = np.asarray(u.atoms.masses, dtype=float)
        except Exception:
            masses = None
    if masses is not None:
        light = masses < PSEUDO_MASS_MAX
        if light.sum() * 2 <= n:
            return [int(i) for i in np.flatnonzero(light)]
    try:
        names = [str(x).strip().upper() for x in u.atoms.names]
    except Exception:
        names = None
    try:
        types = [str(x).strip().upper() for x in u.atoms.types]
    except Exception:
        types = None
    try:
        resindices = [int(r) for r in u.atoms.resindices]
        resnames = [str(r).strip().upper() for r in u.residues.resnames]
    except Exception:
        resindices, resnames = None, None
    pseudo: set[int] = set()
    if types is not None:
        pseudo |= {i for i, t in enumerate(types) if t.startswith("DRUD")}
    if names is None:
        return sorted(pseudo)
    waters = WATER_RESNAMES | _PSEUDO_WATER_RESNAMES
    for i, nm in enumerate(names):
        if nm.startswith(_PSEUDO_NAME_PREFIXES):
            pseudo.add(i)
        elif (nm in _PSEUDO_WATER_SITE_NAMES and resindices is not None
              and resnames[resindices[i]] in waters):
            pseudo.add(i)
    if resindices is None:
        return sorted(pseudo)
    drude = [i for i, nm in enumerate(names)
             if len(nm) >= 2 and nm[0] == "D" and i not in pseudo]
    if not drude:
        return sorted(pseudo)
    try:
        pos = u.atoms.positions
    except Exception:
        return sorted(pseudo)  # no coordinates: no proximity evidence
    by_residue: dict[int, list[int]] = {}
    wanted = {resindices[i] for i in drude}
    for i, ri in enumerate(resindices):
        if ri in wanted:
            by_residue.setdefault(ri, []).append(i)
    for i in drude:
        rest = names[i][1:]
        for j in by_residue[resindices[i]]:
            if j == i:
                continue
            other = names[j]
            if other != rest and not (len(names[i]) == 4 and len(other) > 3
                                      and other.startswith(rest)):
                continue
            if float(np.linalg.norm(pos[i] - pos[j])) <= _DRUDE_PARENT_MAX_A:
                pseudo.add(i)
                break
    return sorted(pseudo)


def _is_polymer_resname(resname: str | None) -> bool:
    """Protein (KNOWN_RESIDUE_CODES) or nucleic (tier-1 normalizer) residue."""
    if not resname:
        return False
    rn = str(resname).strip()
    if rn.upper() in KNOWN_RESIDUE_CODES:
        return True
    return normalize_nucleic_resname(rn) is not None

logger = logging.getLogger("base")


def element_based_vdwradii(u: Universe) -> dict[str, float]:
    """A-04 (red-team 3.2): per-TYPE vdw radius table from repaired ELEMENTS.

    `DefaultGuesser(vdwradii=None)` looks radii up by atom *type*: a single
    unknown type in the whole universe (DUMMY for MW/EP/LP sites, Martini
    beads, force-field names like OW/HW) raised ValueError and ZERO bonds were
    guessed for the entire system — every segment then collapsed into one
    "molecule". MDAnalysis merges a user-supplied table over its own, so we
    supply radii for every type present:

    - mass < 0.5 atom (massless virtual site)  -> 0.0 (never bonds)
    - known repaired element (per 2.7 logic)   -> Bondi radius from MDA tables
    - anything else                            -> 1.5 A audit fallback
    """
    from MDAnalysis.topology.tables import vdwradii as _Bondi

    types = getattr(u.atoms, "types", None)
    if types is None or len(types) == 0:
        return {}
    elements = getattr(u.atoms, "elements", None)
    masses = getattr(u.atoms, "masses", None)
    radii: dict[str, float] = {}
    seen: set = set()
    for i, t in enumerate(types):
        if t in seen:
            continue
        seen.add(t)
        if masses is not None and i < len(masses) and float(masses[i]) < 0.5:
            radius = 0.0  # massless virtual site
        else:
            el = ""
            if elements is not None and i < len(elements):
                raw = str(elements[i]).strip()
                el = raw.upper() if raw else ""  # BH-021: MDA table keys are
                # UPPERCASE ('CL','ZN'); the old .capitalize() lookup missed
                # every two-letter element and fell back to the 1.5 A audit
                # radius (Zn 1.39, Cl 1.75 in the table).
            radius = float(_Bondi[el]) if el in _Bondi else 1.5
        radii[t] = radius
        # 2026-11-29: MDAnalysis >= 2.8 looks the radius up by the UPPERCASED
        # type; a lowercase type ('l': trjconv's truncated Cl element column)
        # was missing from the table, the guesser raised and the whole system
        # got no bonds (MDposit 3213, 3425, 3522, 3548, 3617, 4659, 4660: one
        # unidentified "protein" each). A type spelled so wins its own key.
        if str(t).upper() not in seen:
            radii.setdefault(str(t).upper(), radius)
    return radii


def bonds_insufficient(u) -> bool:
    """wave-2 item 6a/6c: 'enough bonds' predicate — fully bonded systems
    exceed 0.25 bonds per atom (same threshold repair._has_sufficient_bonds
    uses). Partial CONECT (e.g. 1XJR) fails this and must get guessed
    bonds UNIONED in, not skipped."""
    if not hasattr(u.atoms, 'bonds') or len(u.atoms.bonds) == 0:
        return True
    return len(u.atoms.bonds) < u.atoms.n_atoms * 0.25


# W3.1 item 11: metals whose coordination distance exceeds the covalent
# fudge cutoff (heme Fe-N ~2.0 A vs ~1.68 A cutoff with correctly typed
# elements)
_COORDINATION_METAL_ELEMENTS = frozenset({
    "FE", "ZN", "MG", "MN", "CU", "NI", "CO", "MO", "V", "W"})
_COORDINATION_PARTNER_ELEMENTS = frozenset({"N", "O", "S"})
_COORDINATION_CUTOFF_A = 2.6


def bond_stranded_residue_metals(u, report=None) -> int:
    """W3.1 item 11: bond stranded residue metals to their coordination
    partners.

    A metal atom inside a MULTI-ATOM residue can end up with zero
    bonds: metal-ligand coordination distances (heme Fe-N ~2.0 A,
    Zn-finger Zn-S ~2.3 A) exceed the covalent bond-guess fudge
    cutoff, so the metal becomes its own connected component and the
    residue splits into a Fe-free porphyrin plus a phantom 'ion'
    segment (cytc e2e B__v1: HEM verified as C34H30N4O4 plus a bare
    Fe). Bond each STRANDED coordination metal to its same-residue
    N/O/S partners within 2.6 A. Free ions (single-atom residues) are
    never touched — they are legitimately unbonded."""
    import numpy as np
    try:
        elements = [str(e or "").strip().upper() for e in u.atoms.elements]
    except Exception:
        return 0
    try:
        resindices = [int(r) for r in u.atoms.resindices]
    except Exception:
        return 0
    bonded: set[int] = set()
    if hasattr(u.atoms, "bonds") and len(u.atoms.bonds):
        for a, b in u.atoms.bonds.indices:
            bonded.add(int(a))
            bonded.add(int(b))
    by_residue: dict[int, list[int]] = {}
    for i, ri in enumerate(resindices):
        by_residue.setdefault(ri, []).append(i)
    new_bonds: set[tuple[int, int]] = set()
    pos = u.atoms.positions
    for _ri, atoms in by_residue.items():
        if len(atoms) < 2:
            continue  # single-atom residue: a free ion, keep it
        stranded_metals = [
            i for i in atoms
            if i not in bonded
            and elements[i] in _COORDINATION_METAL_ELEMENTS]
        if not stranded_metals:
            continue
        partners = [i for i in atoms
                    if elements[i] in _COORDINATION_PARTNER_ELEMENTS]
        if not partners:
            continue
        for mi in stranded_metals:
            for pi in partners:
                d = float(np.linalg.norm(pos[mi] - pos[pi]))
                if 0.1 < d <= _COORDINATION_CUTOFF_A:
                    new_bonds.add((min(mi, pi), max(mi, pi)))
    if not new_bonds:
        return 0
    existing: set[tuple[int, int]] = set()
    if hasattr(u.atoms, "bonds") and len(u.atoms.bonds):
        existing = {tuple(sorted((int(a), int(b))))
                    for a, b in u.atoms.bonds.indices}
    merged = sorted(existing | new_bonds)
    if hasattr(u.atoms, "bonds"):
        u.del_TopologyAttr("bonds")
    from MDAnalysis.core.topologyattrs import Bonds
    u.add_TopologyAttr(Bonds(merged))
    if report is not None:
        try:
            report.metal_coordination_bonds = len(new_bonds)
        except Exception:
            pass
    logger.info(
        f"bond_stranded_residue_metals: added {len(new_bonds)} "
        f"coordination bonds to stranded residue metals")
    return len(new_bonds)


def guess_bonds_union(u, vdwradii, fudge_factor: float, logger=logging,
                      exclude_atoms=None) -> int:
    """Guess bonds from coordinates and UNION them with the existing
    (CONECT) bonds — the guesser must never drop authored bonds (wave-2
    item 6a; 1XJR-type partial CONECT). MDAnalysis' guess_TopologyAttrs
    skips attributes that already exist, so the union dance is:
    snapshot → del → guess → re-add (re-add replaces). On guesser failure
    the original bonds are restored.

    exclude_atoms: universe indices that never get a GUESSED bond
    (2026-11-21, mdval audit item 5: pseudo particles; None = find them).

    Returns the final bond count (0 only when truly nothing could be made).
    """
    from MDAnalysis.core.topologyattrs import Bonds
    from .coordinates import coordinates_absent
    existing: set[tuple[int, int]] = set()
    if hasattr(u.atoms, 'bonds') and len(u.atoms.bonds):
        existing = {tuple(sorted((int(a), int(b)))) for a, b in u.atoms.bonds.indices}
    if coordinates_absent(u):
        return len(existing)  # dm1 audit (L2): no geometry to guess from
    from .coordinates import periodic_box
    box = periodic_box(u)  # dm1 audit (L7): .gro-only loads, minimum image
    try:
        if hasattr(u.atoms, 'bonds'):
            u.del_TopologyAttr('bonds')
        u.guess_TopologyAttrs(
            context="default",
            to_guess=['bonds'],
            vdwradii=vdwradii,
            fudge_factor=fudge_factor,
            lower_bound=0.1,
            **({"box": box} if box is not None else {}),
        )
    except Exception as exc:
        # restore authored bonds on any guesser failure
        if existing:
            u.add_TopologyAttr(Bonds(sorted(existing)))
        logger.warning(f"guesser failed during union guess: {exc}")
        return len(existing)
    guessed: set[tuple[int, int]] = set()
    if hasattr(u.atoms, 'bonds') and len(u.atoms.bonds):
        guessed = {tuple(sorted((int(a), int(b)))) for a, b in u.atoms.bonds.indices}
    if box is None:
        from .coordinates import periodic_box_loose
        loose = periodic_box_loose(u)
        if loose is not None:
            try:
                guessed |= _close_residues_across_faces(
                    u, existing | guessed, loose, vdwradii, fudge_factor)
            except Exception as exc:  # never fail a load over this
                logger.warning(f"closing residues across box faces failed: {exc}")
    # bughunt BH-020: a GUESSED bond between two different residues is
    # solvent-solvent contamination, not chemistry — two crystal waters
    # 1.4 A apart (alternate positions) became O=O and verified as
    # PubChem 977 (molecular oxygen) at 84. Never guess bonds across a
    # water residue; authored CONECT bonds (the `existing` set) survive.
    if guessed:
        from ..molecules.instances import WATER_RESNAMES
        try:
            resindices = u.atoms.resindices
            resnames = [str(rn).strip().upper() for rn in u.residues.resnames]
            def _is_water_atom(ai: int) -> bool:
                ri = int(resindices[ai])
                return 0 <= ri < len(resnames) and resnames[ri] in WATER_RESNAMES

            guessed = {
                (a, b) for a, b in guessed
                if not (_is_water_atom(a) and int(resindices[b]) != int(resindices[a]))
                and not (_is_water_atom(b) and int(resindices[a]) != int(resindices[b]))
            }
        except Exception:
            pass  # no residue table (LAMMPS .data): unchanged behaviour
    # 2026-11-21 (mdval audit item 5): a Drude particle 0.1 A from its
    # parent bonds to everything around it — pseudo particles get no
    # guessed bonds (before the hydrogen pruning, which must not prefer
    # a lone pair over the real partner).
    if guessed:
        if exclude_atoms is None:
            try:
                exclude_atoms = find_pseudo_particles(u)
            except Exception:
                exclude_atoms = ()
        excluded = set(int(i) for i in exclude_atoms)
        if excluded:
            guessed = {(a, b) for a, b in guessed
                       if a not in excluded and b not in excluded}
    # 2026-11-21 (mdval audit item 4): a GUESSED H-H bond is never chemistry
    # outside H2 — geminal hydrogens 0.5-1.2 A apart in a strained frame
    # (CHARMM-GUI step5_input, YiiP_system.pdb) bonded to each other, and
    # every POPE copy became its own species (figshare/8202149: 50 POPE
    # variants, identification ran out of time). Authored bonds are kept.
    if guessed:
        guessed = _drop_guessed_hydrogen_pairs(u, guessed - existing) | (guessed & existing)
    union = sorted(existing | guessed)
    if union:
        # wave-2 item 6b: a guessed proton can sit within fudge of several
        # donors (cetirizine N-H...O class) — keep only the shortest bond
        # per hydrogen. Skipped when elements are unknown.
        pruned = _prune_multi_bonded_hydrogens(u, set(union))
        u.add_TopologyAttr(Bonds(sorted(pruned)))
        return len(pruned)
    return 0


def _close_residues_across_faces(u, bonds: set, box, vdwradii,
                                 fudge_factor: float) -> set:
    """dm2 coordinates check (2026-12-06): bonds that close a residue cut by
    a face of a box only loosely trusted (coordinates.periodic_box_loose).

    For every residue whose atoms fall into several fragments of `bonds`,
    bonds are guessed among its own atoms under the box (minimum image).
    They are kept only when they make the residue one fragment: a lipid
    cut by the face is closed, while a file whose box is not the periodic
    one, with all waters in one residue, gains nothing. Bonds between
    residues are never added. Returns the bonds to add."""
    import numpy as np
    from MDAnalysis.guesser.default_guesser import DefaultGuesser
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    n = u.atoms.n_atoms
    resix = np.asarray(u.atoms.resindices)
    if bonds:
        arr = np.array(sorted(bonds), dtype=np.int64)
        graph = coo_matrix((np.ones(len(arr)), (arr[:, 0], arr[:, 1])), shape=(n, n))
    else:
        graph = coo_matrix((n, n))
    _, labels = connected_components(graph, directed=False)
    pairs = np.unique(resix.astype(np.int64) * n + labels)
    counts = np.bincount(pairs // n, minlength=len(u.residues))
    split = np.nonzero(counts > 1)[0]
    if not len(split):
        return set()
    split_set = set(int(r) for r in split)
    own_bonds: dict[int, list] = {}
    for a, b in bonds:
        ra = int(resix[a])
        if ra in split_set and ra == int(resix[b]):
            own_bonds.setdefault(ra, []).append((a, b))
    guesser = DefaultGuesser(u, box=box, vdwradii=vdwradii,
                             fudge_factor=fudge_factor, lower_bound=0.1)
    added: set[tuple[int, int]] = set()
    for ri in split_set:
        atoms = u.residues[ri].atoms
        new = {tuple(sorted((int(a), int(b))))
               for a, b in guesser.guess_bonds(atoms=atoms, coords=atoms.positions)} - bonds
        if not new:
            continue
        idx = atoms.ix
        local = {int(a): k for k, a in enumerate(idx)}
        edges = [(local[a], local[b]) for a, b in own_bonds.get(ri, []) + sorted(new)]
        e = np.array(edges, dtype=np.int64)
        m = coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(len(idx), len(idx)))
        if connected_components(m, directed=False)[0] == 1:
            added |= new
    if added:
        logger.info(f"closed residues across box faces: {len(added)} bonds")
    return added


def _drop_guessed_hydrogen_pairs(u, guessed: set) -> set:
    """2026-11-21 (mdval audit item 4): drop guessed H-H bonds when BOTH
    hydrogens also bond a heavy atom (H2, or a hydrogen whose only partner
    is the other H, keeps its bond — no stranded atoms). Unchanged when the
    universe has no elements."""
    try:
        elements = [str(e).strip().upper() for e in u.atoms.elements]
    except Exception:
        return guessed
    hydrogen = {"H", "D"}
    heavy_bonded: set[int] = set()
    hh: set[tuple[int, int]] = set()
    for a, b in guessed:
        ea, eb = elements[a], elements[b]
        if ea in hydrogen and eb in hydrogen:
            hh.add((a, b))
        elif ea in hydrogen:
            heavy_bonded.add(a)
        elif eb in hydrogen:
            heavy_bonded.add(b)
    if not hh:
        return guessed
    drop = {(a, b) for a, b in hh if a in heavy_bonded and b in heavy_bonded}
    return guessed - drop


def _prune_multi_bonded_hydrogens(u, bond_pairs: set) -> set:
    """wave-2 item 6b: the radius guesser can bond one hydrogen to several
    donors (the proton lies within the vdw fudge of both N and O, e.g.
    cetirizine's N-H...O). Keep at most ONE bond per hydrogen — the
    shortest. Applies uniformly to authored+guessed bonds; atoms without
    element info are left untouched."""
    if not hasattr(u.atoms, 'elements') or u.atoms.n_atoms == 0:
        return bond_pairs
    try:
        elements = [str(e).capitalize() for e in u.atoms.elements]
    except Exception:
        return bond_pairs
    pos = u.atoms.positions
    drop: set[tuple[int, int]] = set()
    by_h: dict[int, list[tuple[float, tuple[int, int]]]] = {}
    for a, b in bond_pairs:
        for h, o in ((a, b), (b, a)):
            if elements[h] == 'H' and elements[o] != 'H':
                d = float(np.linalg.norm(pos[h] - pos[o]))
                by_h.setdefault(h, []).append((d, tuple(sorted((h, o)))))
    for h, cands in by_h.items():
        if len(cands) > 1:
            keep = min(cands)[1]
            drop.update(bp for _d, bp in cands if bp != keep)
    return bond_pairs - drop


@dataclass
class RepairReport:
    elements_guessed: int = 0
    # W3.1-2: provenance of the element assignment — "topology" (real
    # topology/PDB element data), "repaired" (re-derived by us from
    # names/masses because the source was missing or parser-guessed),
    # or "coarse_grained_blank".
    elements_source: str = ""
    # 2026-11-21 (mdval audit item 8b): the coarse-grained verdict itself
    # (run level), why, and the model family when recognisable ("Martini")
    coarse_grained: bool = False
    coarse_grained_reason: str = ""
    coarse_grained_model: str = ""
    masses_guessed: int = 0
    names_fixed: int = 0
    bonds_guessed: int = 0
    # W3.1 item 11: coordination bonds added to stranded residue
    # metals (heme Fe, chlorophyll Mg, Fe-S clusters)
    metal_coordination_bonds: int = 0
    # 2026-11-21 (mdval audit item 5): pseudo particles (Drude, lone pairs,
    # virtual sites) kept out of the chemistry. pseudo_indices is the
    # facade's input (universe indices; not serialised, can be large).
    pseudo_particles: int = 0
    pseudo_particle_names: list[str] = field(default_factory=list)
    pseudo_bonds_removed: int = 0
    pseudo_indices: list[int] | None = None
    # 2026-11-21 (mdval audit item 6c): atoms whose blank segment id was
    # named (segids_named: the label used)
    blank_segid_atoms: int = 0
    segids_named: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "elements_guessed": self.elements_guessed,
            "elements_source": self.elements_source,
            "coarse_grained": self.coarse_grained,
            "coarse_grained_reason": self.coarse_grained_reason,
            "coarse_grained_model": self.coarse_grained_model,
            "masses_guessed": self.masses_guessed,
            "names_fixed": self.names_fixed,
            "bonds_guessed": self.bonds_guessed,
            "metal_coordination_bonds": self.metal_coordination_bonds,
            "pseudo_particles": self.pseudo_particles,
            "pseudo_particle_names": self.pseudo_particle_names,
            "pseudo_bonds_removed": self.pseudo_bonds_removed,
            "blank_segid_atoms": self.blank_segid_atoms,
            "segids_named": self.segids_named,
            "warnings": self.warnings,
        }


class TopologyRepair:
    def __init__(self, universe: Universe, config: RunConfig):
        self.u = universe
        self.config = config
        self.report = RepairReport()

    def run(self) -> RepairReport:
        """Run all enabled repairs."""
        # 2026-11-21 (mdval audit item 5): pseudo particles first — element,
        # mass and bond guessing must all leave them alone.
        self._find_pseudo_particles()
        if self.config.loader.guess_missing_elements:
            self.guess_elements()
        if self.config.loader.guess_missing_masses:
            self.guess_masses()
        if self.config.loader.guess_missing_names:
            self.fix_names()
        # 2026-11-21 (mdval audit item 1): guess whenever the topology has
        # too few bonds (a PDB without CONECT), not only when asked;
        # guess_bonds() leaves sufficient authored bonds alone.
        if self.config.loader.guess_missing_bonds or not self._has_sufficient_bonds():
            self.guess_bonds()
            # W3.1 item 11: a stranded metal inside a multi-atom residue
            # (heme Fe, chlorophyll Mg, Fe-S clusters) must be bonded to
            # its coordination partners — see bond_stranded_residue_metals.
            self.bond_stranded_residue_metals()
        self._detach_pseudo_particles()

        # 2026-11-21 (mdval audit item 6c): a blank segment id gets a name
        # before the duplicates are split
        self._name_blank_segids()
        # Deduplicate segids to prevent protein and water chains from merging
        self._deduplicate_segids()
        
        return self.report

    def _find_pseudo_particles(self) -> set[int]:
        """2026-11-21 (mdval audit item 5) — see find_pseudo_particles."""
        if getattr(self, "_pseudo", None) is not None:
            return self._pseudo
        try:
            found = find_pseudo_particles(self.u)
        except Exception as exc:  # never fail a load over the detector
            logger.warning(f"pseudo-particle detection failed: {exc}")
            found = []
        self._pseudo = set(found)
        self.report.pseudo_particles = len(found)
        self.report.pseudo_indices = list(found)
        if found:
            try:
                names = self.u.atoms[np.asarray(found, dtype=np.int64)].names
                counts: dict[str, int] = {}
                for nm in names:
                    counts[str(nm)] = counts.get(str(nm), 0) + 1
                self.report.pseudo_particle_names = [
                    nm for nm, _c in sorted(counts.items(),
                                            key=lambda kv: (-kv[1], kv[0]))[:8]]
            except Exception:
                pass
            logger.info(f"pseudo particles (Drude/lone pair/virtual site): "
                        f"{len(found)} kept out of the chemistry")
        return self._pseudo

    def _detach_pseudo_particles(self) -> None:
        """2026-11-21 (mdval audit item 5): pseudo particles end with a blank
        element and no bonds. The PSF bonds every Drude particle and lone
        pair to its parent; left in place, the facade's fragments (which
        leave the particles out) would see those as bonds cut at the
        fragment edge and cap each parent with a hydrogen."""
        pseudo = self._find_pseudo_particles()
        if not pseudo:
            return
        idx = np.asarray(sorted(pseudo), dtype=np.int64)
        if hasattr(self.u.atoms, 'elements'):
            elements = np.asarray(self.u.atoms.elements, dtype=object)
            if any(str(e).strip() for e in elements[idx]):
                elements[idx] = ""
                self.u.atoms.elements = list(elements)
        # a name/proximity-found particle may carry a name-GUESSED mass
        # (PDB-only 'DC21' -> D); zero it so is_pseudo_particle holds for
        # every particle found here (trusted masses are already < 0.5)
        if hasattr(self.u.atoms, 'masses'):
            masses = np.asarray(self.u.atoms.masses, dtype=float)
            heavy = idx[masses[idx] >= PSEUDO_MASS_MAX]
            if len(heavy):
                masses[heavy] = 0.0
                self.u.atoms.masses = masses
        if not hasattr(self.u.atoms, 'bonds') or not len(self.u.atoms.bonds):
            return
        pairs = np.asarray(self.u.atoms.bonds.indices, dtype=np.int64).reshape(-1, 2)
        touch = np.isin(pairs, idx).any(axis=1)
        dropped = int(touch.sum())
        if not dropped:
            return
        from MDAnalysis.core.topologyattrs import Bonds
        keep = [(int(a), int(b)) for a, b in pairs[~touch]]
        self.u.del_TopologyAttr('bonds')
        self.u.add_TopologyAttr(Bonds(keep))
        self.report.pseudo_bonds_removed = dropped
        logger.info(f"pseudo particles: {dropped} bonds to them removed")

    def _name_blank_segids(self) -> None:
        """2026-11-21 (mdval audit item 6c): a PDB with some chain IDs blank
        loads those atoms into segment '' (MDAnalysis names the segment
        'SYSTEM' only when EVERY chain ID is blank). The empty name crashed
        the mmCIF writer (figshare 24161301: no system mmCIF, no selectors)
        and made a segment file '.mmcif'. Name it 'SYSTEM' as MDAnalysis
        does, or SYSTEM_<k> when that is taken."""
        if not hasattr(self.u, 'segments') or len(self.u.segments) == 0:
            return
        segids = [str(s) for s in self.u.segments.segids]
        blank = [k for k, s in enumerate(segids) if not s.strip()]
        if not blank:
            return
        used = {s.strip() for s in segids}
        label, k = "SYSTEM", 1
        while label in used:
            label = f"SYSTEM_{k}"
            k += 1
        n_atoms = sum(len(self.u.segments[k].atoms) for k in blank)
        self.u.segments.segids = [label if not s.strip() else s for s in segids]
        self.report.blank_segid_atoms = n_atoms
        self.report.segids_named = label
        self.report.warnings.append(
            f"{n_atoms} atoms without a chain/segment ID placed in segment '{label}'")
        logger.info(f"blank segment id: {n_atoms} atoms named segment '{label}'")

    def _has_elements(self) -> bool:
        """Return True only if ALL atoms have valid chemical element symbols."""
        if not hasattr(self.u.atoms, 'elements'):
            return False
        elements = self.u.atoms.elements
        if len(elements) == 0:
            return False
        
        return all(self._is_valid_element(e) for e in elements)

    def _has_masses(self) -> bool:
        """Return True only if ALL atoms have mass > 0 (pseudo particles
        excepted: a lone pair's 0 is its real mass)."""
        if not hasattr(self.u.atoms, 'masses'):
            return False
        masses = self.u.atoms.masses
        if len(masses) == 0:
            return False
        pseudo = self._find_pseudo_particles()
        return all(m > 0 for i, m in enumerate(masses) if i not in pseudo)

    def _has_names(self) -> bool:
        return hasattr(self.u.atoms, 'names') and any(n for n in self.u.atoms.names)

    def _has_bonds(self) -> bool:
        return hasattr(self.u.atoms, 'bonds') and len(self.u.atoms.bonds) > 0

    def _has_sufficient_bonds(self) -> bool:
        """Return True if the universe has enough bonds for molecule detection."""
        if not self._has_bonds():
            return False
        bond_count = len(self.u.atoms.bonds)
        # 2026-11-21 (mdval audit item 5): pseudo particles are not atoms
        atom_count = self.u.atoms.n_atoms - len(self._find_pseudo_particles())
        # Loose heuristic: fully bonded systems typically exceed 0.25 bonds/atom.
        return bond_count >= atom_count * 0.25

    def guess_elements(self) -> int:
        """Guess missing elements. Returns count of atoms guessed."""
        # W3.1-2: parser-GUESSED elements (ITP atom-type guessing etc.)
        # are untrusted — re-derive them from names/masses below.
        attr = getattr(self.u._topology, 'elements', None)
        self._elements_were_guessed = bool(
            attr is not None and getattr(attr, 'is_guessed', False))
        if self._has_elements() and not self._elements_were_guessed:
            self.report.elements_source = "topology"
            return 0
        self.report.elements_source = "repaired"

        count_before = sum(1 for e in self.u.atoms.elements if self._is_valid_element(e)) if hasattr(self.u.atoms, 'elements') else 0

        # Check if there are ANY blank or invalid elements - if so, use fallback
        # Also use fallback if elements attribute doesn't exist
        has_elements_attr = hasattr(self.u.atoms, 'elements')
        has_invalid = has_elements_attr and any(not self._is_valid_element(e) for e in self.u.atoms.elements)
        has_blanks = has_elements_attr and any(not e or not e.strip() for e in self.u.atoms.elements)
        
        if (self._elements_were_guessed or not has_elements_attr
                or has_blanks or has_invalid):
            # Use custom fallback to fill in blanks/invalid — and to
            # RE-DERIVE parser-guessed elements (W3.1-2: ITP atom-type
            # guessing is not evidence).
            logger.debug("Elements missing/blank/invalid/guessed, using custom fallback")
            self._guess_elements_fallback(
                force_all=self._elements_were_guessed)
        else:
            try:
                self.u.guess_TopologyAttrs(to_guess=['elements'])
            except Exception as exc:
                logger.warning(f"MDAnalysis element guesser failed: {exc}, using custom fallback")
                self._guess_elements_fallback()

        count_after = sum(1 for e in self.u.atoms.elements if self._is_valid_element(e)) if hasattr(self.u.atoms, 'elements') else 0
        # v3.143 (A-11): intentionally blanked virtual sites ARE resolved
        # (they carry no chemistry); count them with the real guesses.
        guessed = count_after - count_before + getattr(self, "_virtual_sites_blanked", 0)
        self.report.elements_guessed += guessed
        if guessed == 0:
            self.report.warnings.append("Could not guess elements for any atoms")
        logger.info(f"Guessed elements for {guessed} atoms")
        return guessed

    def _guess_elements_fallback(self, force_all: bool = False) -> None:
        """Custom element guessing when MDAnalysis fails.
        Tries: atom name prefix → atom type prefix → mass match.
        Only fills in blank/invalid elements, preserves valid ones —
        unless ``force_all`` (W3.1-2: parser-guessed elements are
        untrusted, re-derive every atom)."""
        n_atoms = self.u.atoms.n_atoms
        
        # Get current elements (may have some filled)
        if hasattr(self.u.atoms, 'elements'):
            elements = list(self.u.atoms.elements)
        else:
            elements = [""] * n_atoms

        names = list(self.u.atoms.names) if hasattr(self.u.atoms, 'names') else [None] * n_atoms
        types = list(self.u.atoms.types) if hasattr(self.u.atoms, 'types') else [None] * n_atoms
        masses = list(self.u.atoms.masses) if hasattr(self.u.atoms, 'masses') else [None] * n_atoms
        resnames_arr = list(self.u.atoms.resnames) if hasattr(self.u.atoms, 'resnames') else [None] * n_atoms

        # W3 A3 (BH-038/BH-045): mass provenance + once-per-universe
        # coarse-grained detection. MDAnalysis name-derives guessed masses
        # on element-less PDB/GRO (`topology.masses.is_guessed`); those are
        # not evidence. CG systems keep elements blank entirely.
        masses_attr = getattr(self.u._topology, 'masses', None)
        masses_trusted = bool(
            masses_attr is not None and not getattr(masses_attr, 'is_guessed', False))
        coarse_grained, _cg_why = self._looks_coarse_grained(masses_trusted)
        if masses_trusted:
            masses = self._masses_with_drude_returned(masses)
        if coarse_grained:
            self.report.elements_source = "coarse_grained_blank"
            self.report.coarse_grained = True
            self.report.coarse_grained_reason = _cg_why
            self.report.coarse_grained_model = self._coarse_grained_model()
            self.report.warnings.append(
                f"Coarse-grained topology detected ({_cg_why}) - "
                "elements left blank (no atomistic chemistry to guess)")
            logger.warning("coarse-grained topology detected (%s); elements left blank", _cg_why)

        # wave-2 item 5: residue context for element guessing — single-atom
        # (ion) vs polymer residues decide the name-prefix strategy. Group by
        # resindex (true residue identity, v3.143 A-02).
        resindex_arr = self.u.atoms.resindices if hasattr(self.u.atoms, 'resindices') else None
        # 2026-11-21 (mdval audit item 5): real atoms only — a Drude ion
        # (SOD + DSOD, CLA + DCLA) is a single-atom residue, not 'C' of CLA.
        pseudo = self._find_pseudo_particles()
        if resindex_arr is not None:
            residue_sizes: dict[int, int] = {}
            for i, ri in enumerate(resindex_arr):
                if i in pseudo:
                    continue
                ri = int(ri)
                residue_sizes[ri] = residue_sizes.get(ri, 0) + 1
        else:
            residue_sizes = {}

        for i in range(n_atoms):
            if i in pseudo:
                # 2026-11-21 (mdval audit item 5): a pseudo particle has no
                # element ('DC21'/'LPOA' -> '', 'DSOD' -> Ds, 'OM' -> O before)
                if elements[i]:
                    elements[i] = ""
                    self._virtual_sites_blanked = getattr(self, "_virtual_sites_blanked", 0) + 1
                continue
            # Only guess if element is blank or invalid (or we are
            # re-deriving parser-guessed elements).
            if force_all or not self._is_valid_element(elements[i]):
                resname = resnames_arr[i] if resnames_arr else None
                ri = int(resindex_arr[i]) if resindex_arr is not None else None
                element = self._guess_single_element(
                    existing="",
                    name=names[i] if names else None,
                    mass=masses[i] if masses else None,
                    atom_type=types[i] if types else None,
                    resname=str(resname) if resname is not None else None,
                    residue_atom_count=residue_sizes.get(ri, 0) if ri is not None else 0,
                    mass_trusted=masses_trusted,
                    coarse_grained=coarse_grained,
                )
                if element:
                    elements[i] = element
                elif names[i] is not None and str(names[i]).upper().strip().startswith(
                        ("MW", "EPW", "EP", "LP", "DP", "VS", "DUM")):
                    # v3.143 (A-11/B-13): _guess_single_element returns '' for
                    # virtual-site names — that's an INTENTIONAL blank (no
                    # chemistry), so replace the leftover invalid string.
                    elements[i] = ""
                    self._virtual_sites_blanked = getattr(self, "_virtual_sites_blanked", 0) + 1

        # Add topology attr if missing
        if not hasattr(self.u, 'elements'):
            self.u.add_TopologyAttr('elements', elements)
        else:
            self.u.atoms.elements = elements

    def _masses_with_drude_returned(self, masses: list) -> list:
        """2026-11-21 (mdval audit item 5): a CHARMM Drude particle carries
        0.4 u of its parent's mass (C 11.611, Cl 35.053, Na 22.590) and the
        united-atom/HMR mass rule read the remainder as S+3H for Cl and
        Mg-2H for Na. For element guessing only, each parent gets its
        bonded Drude particles' mass back; the stored masses are kept."""
        pseudo = self._find_pseudo_particles()
        if not pseudo or not hasattr(self.u.atoms, 'bonds') or not len(self.u.atoms.bonds):
            return masses
        try:
            m = np.asarray(masses, dtype=float)
        except (TypeError, ValueError):
            return masses
        mask = np.zeros(len(m), dtype=bool)
        mask[np.asarray(sorted(pseudo), dtype=np.int64)] = True
        pairs = np.asarray(self.u.atoms.bonds.indices, dtype=np.int64).reshape(-1, 2)
        isp = mask[pairs]
        one = isp[:, 0] ^ isp[:, 1]
        if not one.any():
            return masses
        p = np.where(isp[one, 0], pairs[one, 0], pairs[one, 1])
        r = np.where(isp[one, 0], pairs[one, 1], pairs[one, 0])
        mp = m[p]
        sel = (mp > 0) & (mp < PSEUDO_MASS_MAX)
        out = m.copy()
        np.add.at(out, r[sel], mp[sel])
        return [float(x) for x in out]

    def _is_valid_element(self, elem: str) -> bool:
        """Check if element string is a known chemical symbol (case-insensitive)."""
        if not elem or not elem.strip():
            return False
        return elem.strip().capitalize() in ATOMTABLE_ELEMENTS_MASSES

    def _looks_coarse_grained(self, masses_trusted: bool) -> tuple[bool, str]:
        """W3 A3 (BH-038): once-per-universe coarse-grained detection.

        True when ANY holds:
         - trusted topology masses match an element for < 50% of atoms
           (Martini bead masses 45/54/56/72 are not element masses);
         - polymer residues average < 5 atoms and > 50% carry a BB bead;
         - > 50% of atom names are Martini bead names.
        """
        n = self.u.atoms.n_atoms
        try:
            names0 = list(self.u.atoms.names)
        except Exception:
            names0 = []
        try:
            resnames0 = {str(r).strip().upper() for r in self.u.atoms.resnames}
        except Exception:
            resnames0 = set()
        # W3.1-2: all-atom systems (incl. HMR — heavy masses shifted by
        # −2.016/H) are NOT coarse-grained when their atom names are
        # organic and the residues are standard biomolecule residues.
        if names0:
            organic = sum(1 for nm in names0
                          if str(nm).strip()[:1].upper() in _ORGANIC_FIRST) / len(names0)
            standard = any(_is_polymer_resname(r) for r in resnames0)
            martini = sum(1 for nm in names0
                          if _is_martini_name(nm)) / len(names0)
            if organic >= 0.6 and martini <= 0.2 and (standard or not resnames0):
                return False, ""
        if masses_trusted:
            real = [m for m in self.u.atoms.masses if m > 0.5]
            if real:
                matched = sum(1 for m in real if _mass_candidates(float(m)))
                if matched / len(real) < 0.5:
                    return True, (f"topology masses: {matched}/{len(real)} "
                                  f"match an element")
        # name/shape heuristic (element-less PDB/GRO CG)
        if (hasattr(self.u, 'residues') and len(self.u.residues)
                and hasattr(self.u.atoms, 'resnames')):
            prot = [r for r in self.u.residues if _is_polymer_resname(r.resname)]
            if prot:
                mean = sum(r.atoms.n_atoms for r in prot) / len(prot)
                has_bb = sum(1 for r in prot if "BB" in set(r.atoms.names))
                if mean < 5 and has_bb > 0.5 * len(prot):
                    return True, (f"polymer residues avg {mean:.1f} atoms, "
                                  f"BB in {has_bb}/{len(prot)}")
        names = list(getattr(self.u.atoms, 'names', []))
        if names:
            frac = sum(1 for nm in names if _is_martini_name(nm)) / max(n, 1)
            if frac > 0.5:
                return True, f"martini bead names {frac:.0%}"
        # 2026-11-21 (mdval audit item 8b): lipids of a dozen beads. An
        # all-atom lipid has >= 50 atoms (united-atom POPE 52, C6 DHPC 60),
        # a Martini one 8-20 beads.
        lipid_sizes = self._lipid_residue_sizes()
        if len(lipid_sizes) >= 5:
            lipid_sizes.sort()
            median = lipid_sizes[len(lipid_sizes) // 2]
            if median <= 25:
                return True, (f"lipid residues median {median} atoms "
                              f"({len(lipid_sizes)} lipids)")
        return False, ""

    def _lipid_residue_sizes(self) -> list[int]:
        """Atom counts of the lipid-named residues (all-atom or Martini
        names), at most 2000 residues sampled."""
        from ..molecules.instances import CG_LIPID_RESNAMES, LIPID_RESNAMES
        names = LIPID_RESNAMES | CG_LIPID_RESNAMES
        sizes: list[int] = []
        try:
            residues = self.u.residues
        except Exception:
            return sizes
        for res in residues:
            try:
                if str(res.resname).strip().upper() in names:
                    sizes.append(int(res.atoms.n_atoms))
            except Exception:
                continue
            if len(sizes) >= 2000:
                break
        return sizes

    def _coarse_grained_model(self) -> str:
        """2026-11-21 (mdval audit item 8b): 'Martini' when Martini bead
        names make up a fifth of the atoms (Martini 2 and 3 share them),
        otherwise '' (an unrecognised coarse-grained model)."""
        try:
            names = list(self.u.atoms.names)
        except Exception:
            return ""
        if not names:
            return ""
        frac = sum(1 for nm in names if _is_martini_name(nm)) / len(names)
        return "Martini" if frac >= 0.2 else ""

    def _guess_single_element(self, existing: str, name: str | None, mass: float | None,
                              atom_type: str | None,
                              resname: str | None = None,
                              residue_atom_count: int = 0,
                              mass_trusted: bool = True,
                              coarse_grained: bool = False) -> str:
        """Guess element for a single atom from multiple sources.

        Wave-2 item 5 (GitHub #2): the old order (1-letter name prefix first,
        then a 2-letter lookup that compared ``.upper()`` against title-case
        keys — i.e. NEVER matched — then atom type, mass LAST) turned CHARMM
        ions into wrong elements: SOD → S, CLA → C, NA → N, CL → C even with
        mass 35.45 present. New priority order:
          1. exact name guards (water, virtual sites);
          2. MASS when present and > 0.5 (unambiguous for Cl/C, Na/N, Ca/C);
          3. single-atom ion RESIDUE names (SOD, POT, CLA, NA+, ...);
          4. name prefixes — 2-letter (properly capitalised) BEFORE 1-letter
             for single-atom and non-polymer residues (ligand CL1/BR1);
             inside protein/NA residues the 1-letter prefix stays first
             (protein CA must remain carbon, not calcium);
          5. atom type prefix (unchanged);
          6. mass fallback (unchanged behaviour for pathological masses).
        """
        # Note: existing is intentionally ignored here - caller passes "" for invalid elements

        if name:
            name_upper = name.upper().strip()

            # Special handling for water atoms (common in GROMACS)
            if name_upper.startswith('OW') or name_upper.startswith('OH2'):
                return 'O'
            if name_upper.startswith('HW') or name_upper.startswith('H1') or name_upper.startswith('H2'):
                return 'H'
            # v3.143 (A-11/B-13): virtual sites / lone-pair / massless
            # particles (TIP4P MW*, AMBER EPW, CGenFF LP*, Drude DP*) carry
            # NO chemistry. Guessing 'O' for MW turned TIP4P water into
            # H2O2 (hydrogen peroxide) for formula resolvers; leave them
            # element-blank — the facade's pseudo-atom exclusion (mass<0.5)
            # keeps them out of composition and completeness checks.
            if name_upper.startswith(('MW', 'EPW', 'EP', 'LP', 'DP', 'VS', 'DUM')):
                return ''
            # 2026-11-21 (mdval audit item 5): SWM4/TIP4P 'OM' is the
            # massless M site, not oxygen — unless the topology gives it
            # an atom's mass. Drude particles (D<parent>) need residue
            # context: find_pseudo_particles blanks them in the caller.
            if (name_upper in _PSEUDO_WATER_SITE_NAMES
                    and not (mass_trusted and mass is not None and mass > 0.5)):
                return ''

        # W3 A3: coarse-grained systems keep elements blank upstream.
        if coarse_grained:
            return ''

        # 2. Mass first — but ONLY when the mass came from the topology
        # (mass_trusted). MDAnalysis name-derives guessed masses on
        # element-less PDB/GRO: trusting them inverted every ambiguity
        # (IRE CAL -> Ca, HEM NA -> Na, Martini -> Sc/Po).
        if mass_trusted and mass is not None and mass > 0.5:
            # W3.1-2: united-atom/HMR-aware mass rule, name breaks ties.
            elem = _element_from_mass_name(float(mass), name)
            if elem:
                return elem

        single_atom = residue_atom_count == 1
        non_polymer = not _is_polymer_resname(resname)

        # 3. Single-atom NON-polymer residues: ion table by RESNAME first,
        # then atom name (the old code keyed on the name only), then the
        # existing residue-aware logic WITHOUT the mass hop again.
        if single_atom and non_polymer and name:
            ion = _ION_RESNAME_ELEMENTS.get((resname or "").upper().strip())
            if not ion:
                ion = _ION_RESNAME_ELEMENTS.get(name.upper().strip())
            if ion:
                return ion

        # 4. Name prefixes, residue-context aware (W3 A3 restructure):
        #    4a. exact-name allowlist ^(CL|BR|FE|ZN|MG|MN|CU|NI|SE)digit*'?$;
        #    4b. organic first letter (C N O S P H F I) after leading digits;
        #    4c. the legacy residue-capitalisation ladder — but NEVER a
        #        two-letter element from: CA CD CE NA NB NE HG OS SC PO CO.
        if name:
            name_upper = name.upper().strip()
            stripped = name_upper.lstrip("0123456789")
            m = _EXACT_NAME_RE.match(stripped)
            if m:
                return EXACT_NAME_ELEMENTS[m.group(1)]
            if stripped and stripped[0] in _ORGANIC_FIRST:
                return stripped[0]

            two_letter_first = single_atom or non_polymer

            if two_letter_first and len(stripped) >= 2:
                two_char = stripped[:2].capitalize()
                if two_char in ATOMTABLE_ELEMENTS_MASSES and two_char not in _NEVER_FROM_NAME:
                    return two_char

            first_char = stripped[:1].upper() if stripped else ""
            if first_char and first_char in ATOMTABLE_ELEMENTS_MASSES:
                return first_char

            if not two_letter_first and len(stripped) >= 2:
                # polymer path: 2-letter only after 1-letter failed
                two_char = stripped[:2].capitalize()
                if two_char in ATOMTABLE_ELEMENTS_MASSES and two_char not in _NEVER_FROM_NAME:
                    return two_char

            # Full alpha prefix (properly capitalised this time)
            prefix = ""
            for c in name:
                if c.isalpha():
                    prefix += c
                else:
                    break
            prefix = prefix.capitalize()
            if prefix in ATOMTABLE_ELEMENTS_MASSES and prefix not in _NEVER_FROM_NAME:
                return prefix

        # 5. From atom type: exact ion-style types only — never
        # substrings (W3.1-2: amber 'NA' is aromatic N, not sodium;
        # SDS/OPLS 'opls_*' says nothing reliable) then first letter.
        if atom_type:
            t = atom_type.strip().upper()
            if t in _EXACT_TYPE_IONS:
                return _EXACT_TYPE_IONS[t]
            if t[:1] in ("C", "N", "O", "H", "S", "P"):
                return t[0]

        # 6. From mass (only when topology-trusted; name-derived masses on
        # element-less PDB/GRO are not evidence - W3 A3).
        if mass_trusted and mass is not None:
            for elem, elem_mass in ATOMTABLE_ELEMENTS_MASSES.items():
                if abs(elem_mass - mass) <= ATOMTABLE_ELEMENT_MASS_CONFIDENCE_THRESHOLD:
                    return elem

        return ""

    def guess_masses(self) -> int:
        """Guess missing masses from elements."""
        if self._has_masses():
            return 0

        count_before = sum(1 for m in self.u.atoms.masses if m > 0) if hasattr(self.u.atoms, 'masses') else 0

        # Check if there are ANY zero masses - if so, use fallback to fill them
        has_zero_masses = hasattr(self.u.atoms, 'masses') and any(m <= 0 for m in self.u.atoms.masses)
        
        if has_zero_masses:
            # Use custom fallback to fill in blanks without disturbing existing masses
            logger.debug("Some masses missing/zero, using custom fallback to fill blanks")
            self._guess_masses_fallback()
        else:
            try:
                self.u.guess_TopologyAttrs(to_guess=['masses'])
            except Exception as exc:
                logger.warning(f"MDAnalysis mass guesser failed: {exc}, using custom fallback")
                self._guess_masses_fallback()

        count_after = sum(1 for m in self.u.atoms.masses if m > 0) if hasattr(self.u.atoms, 'masses') else 0
        guessed = count_after - count_before
        self.report.masses_guessed += guessed
        logger.info(f"Guessed masses for {guessed} atoms")
        return guessed

    def _guess_masses_fallback(self) -> None:
        """Custom mass guessing from elements. Only fills zero/missing masses."""
        n_atoms = self.u.atoms.n_atoms

        # Get current masses
        if hasattr(self.u.atoms, 'masses'):
            masses = list(self.u.atoms.masses)
        else:
            masses = [0.0] * n_atoms

        elements = list(self.u.atoms.elements) if hasattr(self.u.atoms, 'elements') else [None] * n_atoms
        # 2026-11-21 (mdval audit item 5): a virtual site's 0 is its mass
        # (SWM4 OM became 16 u once guessed as O)
        pseudo = self._find_pseudo_particles()
        for i in range(n_atoms):
            # Only fill if mass is zero or missing
            if masses[i] <= 0 and i not in pseudo:
                elem = elements[i] if i < len(elements) else None
                # Defensive: only look up mass if element is valid
                if elem and elem.strip().capitalize() in ATOMTABLE_ELEMENTS_MASSES:
                    masses[i] = ATOMTABLE_ELEMENTS_MASSES[elem.strip().capitalize()]

        if not hasattr(self.u, 'masses'):
            self.u.add_TopologyAttr('masses', masses)
        else:
            self.u.atoms.masses = masses

    def fix_names(self) -> int:
        """Fix duplicate or missing atom names. Returns count fixed."""
        if not self._has_names():
            self.report.warnings.append("Atom names completely missing, cannot fix")
            return 0

        n_atoms = self.u.atoms.n_atoms
        names = list(self.u.atoms.names)

        # Check for duplicates within residues
        fixed_count = 0

        # Group atoms by residue. Hoist attribute arrays ONCE before the
        # O(n) loop: atomgroup.resids[i]/resnames[i] per-iteration triggers a
        # full-array materialization per access (O(n^2)) — measured 60.6 s on
        # an 82k-atom GROMACS TPR fixing 0 names; hoisted form is sub-second
        # (empirical A'-wave diagnosis, 2026-10-20).
        resids_arr = self.u.atoms.resids if hasattr(self.u.atoms, 'resids') else None
        resnames_arr = self.u.atoms.resnames if hasattr(self.u.atoms, 'resnames') else None
        # v3.143 (red-team A-02): group by true residue identity (resindex),
        # not (resid, resname) — homo-oligomers / per-chain numbering must not
        # have chain B atoms renamed (name CA needed intact for ca_only_pdb).
        resindex_arr = self.u.atoms.resindices if hasattr(self.u.atoms, 'resindices') else None
        residue_atoms = {}
        for i in range(n_atoms):
            if resindex_arr is not None:
                key = int(resindex_arr[i])
            else:
                resid = int(resids_arr[i]) if resids_arr is not None else 0
                resname = str(resnames_arr[i]) if resnames_arr is not None else ""
                key = (resid, resname)
            if key not in residue_atoms:
                residue_atoms[key] = []
            residue_atoms[key].append(i)

        new_names = names[:]
        for key, atom_indices in residue_atoms.items():
            seen = set()
            for idx in atom_indices:
                name = new_names[idx]
                if not name or name in seen:
                    # Generate unique name
                    suffix = 1
                    candidate = f"{name or 'AT'}{suffix}" if name else f"AT{idx}"
                    while candidate in seen:
                        suffix += 1
                        candidate = f"{name or 'AT'}{suffix}" if name else f"AT{idx}{suffix}"
                    new_names[idx] = candidate
                    fixed_count += 1
                seen.add(new_names[idx])

        if fixed_count > 0:
            self.u.atoms.names = new_names
            self.report.names_fixed += fixed_count
            logger.info(f"Fixed {fixed_count} duplicate/missing atom names")
        return fixed_count

    def guess_bonds(self) -> int:
        """Guess bonds from positions using DefaultGuesser.

        Wave-2 item 6a: guess when bonds are INSUFFICIENT, not only when
        absent — partial CONECT coverage (1XJR class) got no guessing at
        all before, leaving later topology consumers disconnected. Guessed
        bonds are UNIONED with the authored CONECT set (never replaced)."""
        if self._has_sufficient_bonds():
            return 0

        count = guess_bonds_union(
            self.u,
            vdwradii=element_based_vdwradii(self.u),
            fudge_factor=self.config.loader.bond_guess_vdw_factor,
            logger=logger,
            exclude_atoms=self._find_pseudo_particles(),
        )
        if count == 0:
            self.report.warnings.append("bond_guess_failed: guesser produced no bonds")
        self.report.bonds_guessed = count
        logger.info(f"Bond topology after union guess: {count} bonds")
        return count

    def bond_stranded_residue_metals(self) -> int:
        """W3.1 item 11 — see the module-level function."""
        return bond_stranded_residue_metals(self.u, self.report)

    def _deduplicate_segids(self) -> None:
        """Rename duplicate segids so each segment has a unique identifier.
        
        PDB files sometimes assign the same chain ID to both a protein chain
        and its associated water/ions. This merges them in MDAnalysis and
        corrupts downstream analysis. We rename duplicates by appending an
        index (e.g., 'A' -> 'A_1', 'A' -> 'A_2').
        """
        if not hasattr(self.u, 'segments') or len(self.u.segments) == 0:
            return
        
        segid_list = [seg.segid for seg in self.u.segments]
        segid_counts = {}
        for sid in segid_list:
            segid_counts[sid] = segid_counts.get(sid, 0) + 1
        
        # If no duplicates, nothing to do
        if all(c == 1 for c in segid_counts.values()):
            return
        
        # Build new segids: for duplicates, append occurrence index
        occurrence = {sid: 0 for sid in segid_list}
        new_segids_per_segment = []
        for sid in segid_list:
            occurrence[sid] += 1
            if segid_counts[sid] > 1:
                new_segids_per_segment.append(f"{sid}_{occurrence[sid]}")
            else:
                new_segids_per_segment.append(sid)
        
        # Assign segids to segments using the segments.segids setter
        # MDAnalysis will automatically update atom-level segids
        self.u.segments.segids = new_segids_per_segment

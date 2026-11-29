"""Force-field mapping dictionaries for lipids and glycans."""

from __future__ import annotations

from ..molecules.lipid_names import ALL_ATOM_SHORTHAND, MARTINI_SHORTHAND

# 2026-11-21 (mdval audit item 4): the all-atom map is molecules/lipid_names
# (CHARMM36 + CHARMM-GUI/Slipids names, ~200; was 35 hand-written entries —
# PAPC, PAPS, DSPC, PSM, SOPE... returned None). The B-15 additions (PG
# class, cardiolipins, "ST 27:1;O" cholesterol, SM) are part of it.
# Coarse-grained molecules skip the generator (nothing to verify against);
# the "martini" map gives their by-name lead (loader/fragment_store).
LIPID_FORCEFIELD_MAPS: dict[str, dict[str, str]] = {
    "charmm36": {name.upper(): shorthand for name, shorthand in ALL_ATOM_SHORTHAND.items()},
    # Martini 2 lipidome names with a documented all-atom parent
    "martini": dict(MARTINI_SHORTHAND),
    # GROMOS common names
    "gromos": {
        "POPC": "PC(16:0/18:1(9Z))",
        "DPPC": "PC(16:0/16:0)",
    },
}

GLYCAN_FORCEFIELD_MAPS: dict[str, dict[str, str]] = {
    "charmm36": {
        "GLC": "Hex",
        "GAL": "Hex",
        "MAN": "Hex",
        "FUC": "dHex",
        "NAG": "HexNAc",
        "NGA": "HexNAc",
        "SIA": "NeuAc",
        "NGS": "HexNAc",
        "BGLC": "Hex",
        "AGLC": "Hex",
        "BGAL": "Hex",
        "AGAL": "Hex",
        "BMAN": "Hex",
        "AMAN": "Hex",
        # 2026-11-29 (g2 audit): the CHARMM36 / CHARMM-GUI names of the other
        # N-glycan residues
        "BGLCNA": "HexNAc", "AGLCNA": "HexNAc",
        "BGALNA": "HexNAc", "AGALNA": "HexNAc",
        "AFUC": "dHex", "BFUC": "dHex",
        "ANE5AC": "NeuAc", "BNE5AC": "NeuAc",
    },
    "glycam": {
        "0GA": "Hex",
        "4GB": "Hex",
        "6MB": "Hex",
        "0SA": "NeuAc",
        "0LB": "dHex",
        "0YB": "HexNAc",
    },
    # wave-2 item 8a: PDB CCD codes — what crystallographic deposits (1FC1
    # class) actually carry; the composition classes follow the GlyCosmos
    # vocabulary emitted by GlycanCompositionGenerator.
    "ccd": {
        # hexoses
        "GLC": "Hex", "BGC": "Hex", "AGC": "Hex",
        "GAL": "Hex", "MAN": "Hex", "BMA": "Hex",
        "FRU": "Hex",
        # N-acetylhexosamines
        "NAG": "HexNAc", "NGA": "HexNAc",
        "BNG": "HexNAc", "NDG": "HexNAc",
        # deoxyhexoses
        "FUC": "dHex", "FCA": "dHex", "RAM": "dHex",
        # sialic acids
        "SIA": "NeuAc", "NGC": "NeuGc", "NGE": "NeuGc",
    },
}

# every residue name any glycan forcefield/CCD table knows — the molecule
# typing name-table (wave-2 item 8a; names only, never a composition band)
# The CHARMM36 names added on 2026-11-29 are left out and typed like the
# truncated names below (guarded): AGLCNA is also a lipid A residue, and an E.
# coli LPS (dm2 zenodo/17253572, 10 of 21 residues glycan names, 5 P) would
# have crossed the 50% line and stopped being a lipid.
CHARMM_GLYCANS_GUARDED: frozenset = frozenset({
    "BGLCNA", "AGLCNA", "BGALNA", "AGALNA", "AFUC", "BFUC", "ANE5AC", "BNE5AC",
})
GLYCAN_RESNAMES: frozenset = frozenset(
    name for mapping in GLYCAN_FORCEFIELD_MAPS.values() for name in mapping
) - CHARMM_GLYCANS_GUARDED

# 2026-11-29 (g2 audit): CHARMM glycan names cut to three characters by PDB
# writers (BGLCNA -> BGL, AMAN -> AMA, AFUC -> AFU, ANE5AC -> ANE): 217
# N-glycan segments in 21 MDposit glycoprotein entries were typed "lipid"
# (O-rich band) and never reached the glycan resolvers. Several are also CCD
# codes of unrelated single molecules (BGL, AGL, AGA, AFU, BFU, BNE), so they
# count only inside a multi-residue, sugar-like fragment (universe_facade).
# Value: (class, class when the residue has a nitrogen) - BGL is BGLC or BGLCNA.
CHARMM_TRUNCATED_GLYCANS: dict[str, tuple[str, str]] = {
    "BGL": ("Hex", "HexNAc"), "AGL": ("Hex", "HexNAc"),
    "BGA": ("Hex", "HexNAc"), "AGA": ("Hex", "HexNAc"),
    "AMA": ("Hex", "Hex"), "BMA": ("Hex", "Hex"),
    "AFU": ("dHex", "dHex"), "BFU": ("dHex", "dHex"),
    "ANE": ("NeuAc", "NeuAc"), "BNE": ("NeuAc", "NeuAc"),
}
# names typed as glycan only inside a sugar-shaped fragment (universe_facade 4b)
GUARDED_GLYCAN_RESNAMES: frozenset = frozenset(CHARMM_TRUNCATED_GLYCANS) | CHARMM_GLYCANS_GUARDED

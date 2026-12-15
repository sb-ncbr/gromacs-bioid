"""Force-field mapping dictionaries for lipids and glycans."""

from __future__ import annotations

from ..molecules.lipid_names import ALL_ATOM_SHORTHAND, MARTINI_SHORTHAND

# The all-atom map is molecules/lipid_names
# (CHARMM36 + CHARMM-GUI/Slipids names, ~200 entries, including PAPC, PAPS,
# DSPC, PSM, SOPE...). It covers the PG
# class, cardiolipins, "ST 27:1;O" cholesterol and SM.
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
        # The CHARMM36 / CHARMM-GUI names of the other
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
    # PDB CCD codes — what crystallographic deposits
    # actually carry; the composition classes follow the GlyCosmos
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
# typing name-table (names only, never a composition band)
# The CHARMM36 names below (CHARMM_GLYCANS_GUARDED) are left out and typed like
# the truncated names (guarded): AGLCNA is also a lipid A residue, and an E.
# coli LPS (10 of 21 residues glycan names, 5 P) would
# have crossed the 50% line and stopped being a lipid.
CHARMM_GLYCANS_GUARDED: frozenset = frozenset({
    "BGLCNA", "AGLCNA", "BGALNA", "AGALNA", "AFUC", "BFUC", "ANE5AC", "BNE5AC",
})
GLYCAN_RESNAMES: frozenset = frozenset(
    name for mapping in GLYCAN_FORCEFIELD_MAPS.values() for name in mapping
) - CHARMM_GLYCANS_GUARDED

# CHARMM glycan names cut to three characters by PDB
# writers (BGLCNA -> BGL, AMAN -> AMA, AFUC -> AFU, ANE5AC -> ANE): such
# N-glycan segments would be typed "lipid"
# (O-rich band) and never reach the glycan resolvers. Several are also CCD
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

#!/usr/bin/env python3
"""Fig. 1 (g1) — BioID platform overview + three-gate fail-safe scheme.
Programmatic schematic (matplotlib), consistent with fig2/fig3 styling.
g1 revision of draft/figures/gen_fig1.py: layout fixed (stage text inside its
box, wrapped checkpoint text, right-hand label on the page), component counts
from the release (2026-12-01: 39 loading strategies, 29 generators, 34
resolvers incl. the deferred nr/nt/core_nt and the supplementary UniRef50 /
SwissLipids / ChEBI ones, 7 BLAST+ databases), checkpoint statistics read from fig3_basis_g1.json so Fig. 1
and Fig. 3 cannot disagree.
Output: journal/draft/figures_g1/fig1_platform.{pdf,png,svg} (183 mm)."""
import json
import os as _os
ARM = _os.environ.get("ARM", "g2")  # campaign arm (journal/g2: arm copies of the g1 producers)

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

OUT = f"/home/tomsko/work/bat3/journal/draft/figures_{ARM}/fig1_platform"
import os
SUFFIX = os.environ.get("FIG_DATA_SUFFIX", "")  # e.g. _verified -> fig3_basis_g1_verified.json
BASIS = f"/home/tomsko/work/bat3/journal/draft/data/fig3_basis_{ARM}{SUFFIX}.json"

F = json.load(open(BASIS))["panel_a_funnel"]
N_ENT, N_SIG, N_CAND, N_VER = F["entities"], F["signatured"], F["candidate"], F["verified"]
REFUSED_1 = N_ENT - N_SIG
REFUSED_2 = N_SIG - N_CAND
REFUSED_3 = N_CAND - N_VER

def pct(n):
    return f"{100.0 * n / N_ENT:.1f}%"

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 7.0, "axes.linewidth": 0.6,
    "pdf.fonttype": 42, "svg.fonttype": "none",
})
MM = 1 / 25.4
fig = plt.figure(figsize=(180 * MM, 132 * MM))
gs = fig.add_gridspec(2, 1, height_ratios=[1.15, 1.0], left=0.02, right=0.98,
                      top=0.96, bottom=0.03, hspace=0.12)

def plabel(fig_ax, label, title, x=0.0, y=1.07):
    fig_ax.text(x, y, label, transform=fig_ax.transAxes, fontsize=9, fontweight="bold", va="top", ha="left")
    fig_ax.text(x + 0.022, y - 0.004, title, transform=fig_ax.transAxes, fontsize=7.2, va="top", ha="left")

# ================= panel a: pipeline =================
axa = fig.add_subplot(gs[0, 0]); axa.axis("off")
axa.set_xlim(0, 100); axa.set_ylim(0, 100)

STAGES = [
    # (x, w, title, lines, face, edge)
    (1.2, 12.0, "Deposited\nfiles", ["GROMACS · AMBER", "CHARMM · NAMD", "LAMMPS", "PDB · mmCIF"], "#F2F2F2", "0.35"),
    (15.0, 15.5, "1. Loading &\nrepair", ["39 loading strategies", "elements, masses, bonds", "molecules made whole", "metal scan", "every attempt recorded"], "#DCE9F5", "#4C78A8"),
    (32.5, 14.0, "2. Molecule\nextraction", ["segments from topology", "virtual segments", "protein · nucleic acid", "lipid · small molecule", "ion · water"], "#DCE9F5", "#4C78A8"),
    (48.5, 14.5, "3. Signature\ngeneration", ["29 generators", "sequences · structures", "SMILES · InChIKey · SELFIES", "fingerprints · formula", "lipid · glycan · labels"], "#DCE9F5", "#4C78A8"),
    (65.0, 15.0, "4. Database\nannotation", ["34 resolvers", "BLAST+, 7 databases", "RCSB · Foldseek · AlphaFind", "PubChem · ChEMBL · IDSM", "LIPID MAPS · GlyCosmos"], "#DCE9F5", "#4C78A8"),
    (82.0, 16.6, "5. Verification", ["reference record fetched", "similarity measured", "confidence scored", "closest record first", "JSON · mmCIF · web view"], "#DDF0E5", "#009E73"),
]
Y0, H = 55, 41
for x, w, title, lines, fc, ec in STAGES:
    axa.add_patch(FancyBboxPatch((x, Y0), w, H, clip_on=False, boxstyle="round,pad=0.6,rounding_size=1.2",
                                 fc=fc, ec=ec, lw=1.0, zorder=2))
    axa.text(x + w / 2, Y0 + H - 2.5, title, ha="center", va="top", fontsize=7.0,
             fontweight="bold", color="0.1", zorder=3, linespacing=1.15)
    axa.text(x + w / 2, Y0 + H - 15.5, "\n".join(lines), ha="center", va="top",
             fontsize=5.0, color="0.3", zorder=3, linespacing=1.4)
for i in range(len(STAGES) - 1):
    x1, w1 = STAGES[i][0], STAGES[i][1]
    x2 = STAGES[i + 1][0]
    axa.add_patch(FancyArrowPatch((x1 + w1 + 0.7, Y0 + H / 2), (x2 - 0.7, Y0 + H / 2),
                                  arrowstyle="-|>", mutation_scale=9, lw=1.0, color="0.25", zorder=3))
# checkpoint markers under stages 3-5
for xc, label in ((48.5 + 7.25, "CHECKPOINT 1"), (65.0 + 7.5, "CHECKPOINT 2"), (82.0 + 8.3, "CHECKPOINT 3")):
    axa.text(xc, Y0 - 6.5, label, ha="center", fontsize=6.0, fontweight="bold", color="#B279A2")
axa.annotate("", xy=(90.3, Y0 - 9.0), xytext=(48.5 + 7.25, Y0 - 9.0),
             arrowprops=dict(arrowstyle="-", lw=0.7, color="#B279A2", linestyle=(0, (2, 2))))
axa.text(73.1, Y0 - 13.5, "checkpoints (panel b)", ha="center", fontsize=5.4, color="#B279A2")
# reference infrastructure bar
axa.add_patch(FancyBboxPatch((1.2, 10.0), 97.4, 24, clip_on=False, boxstyle="round,pad=0.6,rounding_size=1.2",
                             fc="#FBF6EC", ec="#E69F00", lw=0.9, zorder=2))
axa.text(49.9, 31.0, "Local reference data",
         ha="center", va="top", fontsize=6.2, fontweight="bold", color="#8a5a00", zorder=3)
axa.text(49.9, 23.5, "BLAST+ databases: nr · nt · core_nt · UniRef50 · Swiss-Prot · PDB protein · PDB nucleotide\n"
                      "PubChem mirror (125 million compounds)   ·   ChEMBL   ·   ChEBI   ·   SwissLipids   ·   SIFTS   ·   Foldseek AlphaFold DB   ·   PDB Chemical Component Dictionary\n"
                      "resolver cache   ·   structure search and record retrieval use the public services",
         ha="center", va="top", fontsize=5.2, color="0.35", zorder=3, linespacing=1.45)
axa.add_patch(FancyArrowPatch((22.75, 34.8), (22.75, Y0 - 1.0),
                              arrowstyle="-", lw=0.8, color="#E69F00", linestyle=(0, (3, 2)), zorder=1))
plabel(axa, "a", "The BioID pipeline")

# ================= panel b: the three gates =================
axb = fig.add_subplot(gs[1, 0]); axb.axis("off")
axb.set_xlim(0, 100); axb.set_ylim(0, 100)

axb.text(1.0, 95, "A molecule either passes all three checkpoints or is reported without a verified hit.",
         fontsize=6.4, color="0.15", va="top")

GATES = [
    (9, "CHECKPOINT 1\nSignature generation",
     "does the representation\napply to the molecule?",
     "no protein sequence for a carbohydrate;\nInChIKey only for a fully\nbonded small molecule",
     f"{REFUSED_1:,} molecules without a signature\n({N_SIG:,} of {N_ENT:,} with one)", "#4C78A8"),
    (38, "CHECKPOINT 2\nAnnotation",
     "does a database record meet\nthe resolver's threshold?",
     "no sufficiently similar record\n→ no candidate, rather than\nthe nearest one forced into place",
     f"{REFUSED_2:,} molecules without a candidate\n({pct(REFUSED_2)})", "#F2A93B"),
    (67, "CHECKPOINT 3\nVerification",
     "is the record similar enough\nto the simulated molecule?",
     "reference record compared with the\nsimulation (alignment, TM-score,\nfingerprint); closest record first",
     f"{REFUSED_3:,} molecules rejected ({pct(REFUSED_3)})\n{N_VER:,} verified ({pct(N_VER)})", "#009E73"),
]
BW = 24
for xg, title, q, detail, stat, col in GATES:
    axb.add_patch(FancyBboxPatch((xg, 26), BW, 61, boxstyle="round,pad=0.7,rounding_size=1.2",
                                 fc="white", ec=col, lw=1.2, zorder=2))
    axb.text(xg + BW / 2, 85.5, title, ha="center", va="top", fontsize=6.3, fontweight="bold",
             color=col, zorder=3, linespacing=1.2)
    axb.text(xg + BW / 2, 67.5, q, ha="center", va="center", fontsize=5.7, color="0.1", zorder=3,
             style="italic", linespacing=1.2)
    axb.text(xg + BW / 2, 50.5, detail, ha="center", va="center", fontsize=5.0, color="0.3", zorder=3,
             linespacing=1.4)
    axb.text(xg + BW / 2, 33.0, stat, ha="center", va="center", fontsize=5.6, color=col, zorder=3,
             fontweight="bold", linespacing=1.25)
    if xg > 9:
        axb.add_patch(FancyArrowPatch((xg - 4.4, 56), (xg - 0.8, 56), arrowstyle="-|>",
                                      mutation_scale=9, lw=1.0, color="0.25", zorder=3))
axb.text(3.8, 56, "molecule", fontsize=6.0, ha="center", va="center", color="0.3")
axb.add_patch(FancyArrowPatch((6.6, 56), (8.2, 56), arrowstyle="-|>", mutation_scale=9, lw=1.0, color="0.25"))
axb.add_patch(FancyArrowPatch((91.8, 56), (93.2, 56), arrowstyle="-|>", mutation_scale=9, lw=1.0, color="#009E73"))
axb.text(93.5, 56, "verified\nhits", fontsize=5.6, ha="left", va="center",
         color="#009E73", fontweight="bold", linespacing=1.2)
# outcome legend
axb.text(9, 17, "A molecule stopped at a checkpoint keeps its signatures and candidates in the output, with the reason it stopped.\n"
                 f"Counts: {N_ENT:,} molecules in the MDposit deposits processed by BioID (Extended Data Fig. 2).",
         fontsize=5.4, color="0.35", va="top", linespacing=1.4)
plabel(axb, "b", "The three checkpoints")

fig.savefig(OUT + ".pdf")
fig.savefig(OUT + ".png", dpi=600)
fig.savefig(OUT + ".svg")
print("saved:", OUT)

"""bughunt BH-021: element-case bug in bond-guessing radii.

MDAnalysis's Bondi vdwradii table is keyed UPPERCASE ('CL', 'ZN', 'MG');
the loader looked up `el.capitalize()` ('Cl', 'Zn', 'Mg'), which missed
every two-letter element and silently fell back to the 1.5 A audit radius
(table: Cl 1.75, Zn 1.39, Mg 1.73). Consequences: a 0.55*(1.5+1.55)
cutoff spuriously bonding Zn-O Glu contacts at 1.61 A, and metals with
true bonds just outside the fallback window falling apart (S17 heme).

(The Fe case needs a covalent-radius discussion — BH-024/decision pile —
Fe is absent from the MDA table entirely.)
"""

from unittest import mock

import numpy as np
import pytest
from MDAnalysis import Universe
from MDAnalysis.core.topology import Topology
from MDAnalysis.core.topologyattrs import (
    Atomnames,
    Bonds,
    Elements,
    Masses,
    Resids,
    Resnames,
    Segids,
    Atomtypes,
)

from src_new.config.loader import RunConfig
from src_new.loader.repair import TopologyRepair, element_based_vdwradii


def _universe(elements, bonds=None, spacing=2.0):
    n = len(elements)
    top = Topology(n, 1, 1, attrs=None)
    u = Universe(top)
    u.add_TopologyAttr(Atomnames([f"A{i}" for i in range(n)]))
    u.add_TopologyAttr(Atomtypes([e.capitalize() for e in elements]))
    u.add_TopologyAttr(Elements(elements))
    u.add_TopologyAttr(Masses([12.0] * n))
    u.add_TopologyAttr(Resnames(["LIG"]))
    u.add_TopologyAttr(Resids([1]))
    u.add_TopologyAttr(Segids(["S"]))
    if bonds:
        u.add_TopologyAttr(Bonds(bonds))
    u.load_new(
        np.array([[[i * spacing, 0.0, 0.0] for i in range(n)]], dtype=np.float32),
        format="memory",
    )
    return u


class TestVdwRadiiCase:
    def test_two_letter_elements_get_table_values(self):
        from MDAnalysis.topology.tables import vdwradii
        u = _universe(["ZN", "CL", "MG", "C", "N"])
        radii = element_based_vdwradii(u)
        assert radii["Zn"] == vdwradii["ZN"]
        assert radii["Cl"] == vdwradii["CL"]
        assert radii["Mg"] == vdwradii["MG"]
        assert radii["C"] == vdwradii["C"]
        assert radii["N"] == vdwradii["N"]

    def test_zn_oxygen_contact_no_longer_bonds(self):
        # Zn ... OE2 at 1.61 A was bonded with the 1.5 fallback
        # (0.55*(1.5+1.52)=1.66); with the true radius 1.39 the window is
        # 0.55*(1.39+1.52)=1.60 < 1.61 -> no bond
        u = _universe(["ZN", "O"], bonds=None, spacing=1.61)
        repair = TopologyRepair(u, RunConfig())
        repair.guess_bonds()
        found = {tuple(sorted(b)) for b in u.atoms.bonds.indices}
        assert (0, 1) not in found


def test_lowercase_type_still_gets_bonds(tmp_path):
    """2026-11-29: MDAnalysis looks radii up by the UPPERCASED type; trjconv's
    truncated chlorine element column ('l') left 'L' out of the table, the
    guesser raised and a whole MDposit system got zero bonds."""
    pdb = tmp_path / "lig.pdb"
    pdb.write_text(
        "ATOM      1 Cl1  MOL     1      11.770  -4.060 118.410  1.00  0.00           l\n"
        "ATOM      2  C1  MOL     1      10.900  -2.590 118.000  1.00  0.00           C\n"
        "ATOM      3  C2  MOL     1      11.680  -1.490 117.530  1.00  0.00           C\n"
        "END\n")
    u = Universe(str(pdb))
    report = TopologyRepair(u, RunConfig()).run()
    radii = element_based_vdwradii(u)
    assert "L" in radii and radii["l"] == radii["L"] > 1.5
    assert report.bonds_guessed == 2 and len(u.atoms.bonds) == 2


def test_an_exact_type_keeps_its_own_radius():
    u = _universe(["C", "CA"])
    u.atoms.types = np.array(["ca", "CA"], dtype=object)
    u.add_TopologyAttr(Elements(["C", "CA"]))
    radii = element_based_vdwradii(u)
    assert radii["ca"] == pytest.approx(1.7) and radii["CA"] == pytest.approx(radii_ca := radii["CA"])
    from MDAnalysis.guesser.tables import vdwradii
    assert radii_ca == pytest.approx(vdwradii["CA"])

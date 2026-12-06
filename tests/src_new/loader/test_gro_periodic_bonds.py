"""dm1 audit (L7): a topology-free .gro keeps molecules that cross a box
face whole (bonds guessed under the box, minimum image), the dm1 v5
coordinates tier done inside BioID."""
from pathlib import Path

import pytest

pytest.importorskip("MDAnalysis")

from tests.src_new.loader.test_chainless_topology_w31 import _run_results  # noqa: E402

# butane split across the x face of a 10 nm box (C-C 0.153 nm)
GRO = """butane across the box face
    4
    1BUT     C1    1   9.890   5.000   5.000
    1BUT     C2    2   9.990   5.110   5.000
    1BUT     C3    3   0.090   5.000   5.000
    1BUT     C4    4   0.190   5.110   5.000
  10.00000  10.00000  10.00000
"""


def test_molecule_across_box_face_stays_whole(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    (case / "butane.gro").write_text(GRO)
    data = _run_results(case, tmp_path / "run")
    segs = data["fragments"]["segments"]
    assert len(segs) == 1 and segs[0]["atoms_per_copy"] == 4, segs


def test_box_not_containing_atoms_is_not_used():
    import MDAnalysis as mda
    import numpy as np
    from src_new.loader.coordinates import mark_periodic_bond_guess, periodic_box
    u = mda.Universe.empty(2, trajectory=True)
    u.load_new(np.array([[0.0, 0, 0], [80.0, 0, 0]], dtype=np.float32), format="memory")
    u.dimensions = [10, 10, 10, 90, 90, 90]
    mark_periodic_bond_guess(u)
    assert periodic_box(u) is None


# trjconv output: the molecule crosses the x face AND one atom sits 1.5 A
# outside the box (dm2 coordinates check: zenodo/4643899, 3965797 had atoms
# 1.0-1.7 A out, the box was refused and every lipid at a face was cut)
GRO_OUTSIDE = """butane across the box face, one atom outside the box
    4
    1BUT     C1    1   9.997   5.000   5.000
    1BUT     C2    2  10.150   5.000   5.000
    1BUT     C3    3   0.303   5.000   5.000
    1BUT     C4    4   0.400   5.110   5.000
  10.00000  10.00000  10.00000
"""


def test_atoms_slightly_outside_box_still_use_the_box(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    (case / "butane.gro").write_text(GRO_OUTSIDE)
    data = _run_results(case, tmp_path / "run")
    segs = data["fragments"]["segments"]
    assert len(segs) == 1 and segs[0]["atoms_per_copy"] == 4, segs


@pytest.mark.parametrize("positions, strict, loose", [
    ([[0.0, 0, 0], [100.5, 0, 0]], True, False),    # within 1 A: the box
    ([[0.0, 0, 0], [101.5, 0, 0]], False, True),    # 1.5 A out: loose
    ([[-20.0, 0, 0], [100.0, 0, 0]], False, True),  # within a quarter edge
    ([[0.0, 0, 0], [130.0, 0, 0]], False, False),   # far beyond the box
])
def test_box_strict_and_loose(positions, strict, loose):
    import MDAnalysis as mda
    import numpy as np
    from src_new.loader.coordinates import (mark_periodic_bond_guess,
                                            periodic_box, periodic_box_loose)
    u = mda.Universe.empty(2, trajectory=True)
    u.load_new(np.array(positions, dtype=np.float32), format="memory")
    u.dimensions = [100, 100, 100, 90, 90, 90]
    mark_periodic_bond_guess(u)
    assert (periodic_box(u) is not None) is strict
    assert (periodic_box_loose(u) is not None) is loose


def _repaired(tmp_path, text):
    import MDAnalysis as mda
    from src_new.config.loader import RunConfig
    from src_new.loader.coordinates import mark_periodic_bond_guess
    from src_new.loader.repair import TopologyRepair
    path = tmp_path / "x.gro"
    path.write_text(text)
    u = mda.Universe(str(path))
    mark_periodic_bond_guess(u)
    TopologyRepair(u, RunConfig()).run()
    return u


# a box that is not the periodic one, all molecules in one residue (files
# converted from other engines, zenodo/14713704): a cross-face contact must
# not bond, because it does not make the residue one fragment
GRO_ONE_RESIDUE = """one residue, two molecules, box not periodic
    4
    1MEG     C1    1  10.130   5.000   5.000
    1MEG     C2    2   0.283   5.000   5.000
    1MEG     C3    3   5.000   5.000   5.000
    1MEG     C4    4   5.153   5.000   5.000
  10.00000  10.00000  10.00000
"""


def test_loose_box_closes_only_whole_residues(tmp_path):
    u = _repaired(tmp_path, GRO_OUTSIDE)
    assert len(u.atoms.fragments) == 1
    u = _repaired(tmp_path, GRO_ONE_RESIDUE)
    sizes = sorted(len(f) for f in u.atoms.fragments)
    assert sizes == [1, 1, 2], sizes

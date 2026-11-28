"""dm2 failure analysis (F3): a deposited .top that #includes a standard
force field it does not carry (amber99sb-ildn.ff/forcefield.itp) is read
with GROMACS's own share/gromacs/top; MDAnalysis looked only in
/usr/local/gromacs/share/gromacs/top/, so 22 dm2 runs fell back to the .gro
alone. A force field deposited next to the topology still wins."""
from pathlib import Path

import pytest

pytest.importorskip("MDAnalysis")

from src_new.config.loader import RunConfig
from src_new.loader.strategies import LoadStrategy, gromacs_include_dir, load_with_strategy

FF = """[ defaults ]
1 2 yes 0.5 0.8333
[ atomtypes ]
{t} 12.011 0.0 A 0.3 0.4
"""
TOP = """#include "testff.ff/forcefield.itp"
[ moleculetype ]
MOL 3
[ atoms ]
1 {t} 1 MOL C1 1 0.0 12.011
2 {t} 1 MOL C2 1 0.0 12.011
[ bonds ]
1 2 1
[ system ]
t
[ molecules ]
MOL 1
"""
GRO = "t\n    2\n    1MOL     C1    1   1.000   1.000   1.000\n    1MOL     C2    2   1.150   1.000   1.000\n   3.00000   3.00000   3.00000\n"


def _deposit(tmp_path: Path, atomtype: str = "CT") -> Path:
    d = tmp_path / "input"
    d.mkdir()
    (d / "topol.top").write_text(TOP.format(t=atomtype))
    (d / "conf.gro").write_text(GRO)
    return d


def _gmxlib(tmp_path: Path, atomtype: str = "CT") -> Path:
    lib = tmp_path / "gmxtop"
    (lib / "testff.ff").mkdir(parents=True)
    (lib / "testff.ff" / "forcefield.itp").write_text(FF.format(t=atomtype))
    return lib


def _load(d: Path):
    return load_with_strategy(LoadStrategy.GROMACS_TOP_GRO,
                              {"top": d / "topol.top", "gro": d / "conf.gro"}, RunConfig())


def test_include_found_in_gromacs_top(tmp_path, monkeypatch):
    d = _deposit(tmp_path)
    with pytest.raises(Exception, match="Could not find"):
        _load(d)  # nowhere to find testff.ff
    monkeypatch.setenv("GMXLIB", str(_gmxlib(tmp_path)))
    assert gromacs_include_dir() == str(tmp_path / "gmxtop") + "/"
    u = _load(d)
    assert u.atoms.n_atoms == 2 and len(u.bonds) == 1


def test_deposited_force_field_wins(tmp_path, monkeypatch):
    d = _deposit(tmp_path, atomtype="CX")
    (d / "testff.ff").mkdir()
    (d / "testff.ff" / "forcefield.itp").write_text(FF.format(t="CX"))
    monkeypatch.setenv("GMXLIB", str(_gmxlib(tmp_path, atomtype="CT")))  # a different one
    u = _load(d)
    assert list(u.atoms.types) == ["CX", "CX"]

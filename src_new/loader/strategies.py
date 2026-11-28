from __future__ import annotations

import datetime
import importlib.util
import logging
import os
import shutil
import subprocess
import tempfile
import traceback
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import MDAnalysis
import numpy as np
from MDAnalysis import Universe

from ..config.loader import RunConfig
from ..input.models import InputKind, InputBundle, LoadDecision
from ..results.results_manager import ResultsManager
from .probe import match_atoms, read_source_frame0
from .scale_guard import run_scale_guard

logger = logging.getLogger("base")


class LoadStrategy(str, Enum):
    GROMACS_TPR = "gromacs_tpr"
    # dm1 audit (L1): a .tpr MDAnalysis cannot read (unsupported version,
    # parse error) converted by GROMACS itself (gmx editconf -conect)
    GROMACS_TPR_GMX = "gromacs_tpr_gmx"
    # dm1 audit (L9): an AMBER topology MDAnalysis refuses (CHARMM-to-AMBER
    # "chamber" files) read by ParmEd, with the deposit's own coordinates
    AMBER_PARMED = "amber_parmed"
    # dm1 audit (L2): a topology deposited without any coordinates (.itp,
    # .psf, .prmtop only); sequences and chemistry come from the topology,
    # coordinate-based signatures and stereo are skipped
    TOPOLOGY_ONLY = "topology_only"
    # dm1 audit (L6): Desmond/Maestro .cms/.mae (own reader)
    DESMOND_CMS = "desmond_cms"
    GROMACS_TPR_GRO = "gromacs_tpr_gro"
    GROMACS_TOP_GRO = "gromacs_top_gro"
    GROMACS_ITP_GRO = "gromacs_itp_gro"
    AMBER_PRMTOP_NC = "amber_prmtop_nc"
    AMBER_PARM7_NC = "amber_parm7_nc"
    AMBER_PRMTOP_XTC = "amber_prmtop_xtc"
    AMBER_PARM7_XTC = "amber_parm7_xtc"
    CHARMM_PSF_PDB = "charmm_psf_pdb"
    CHARMM_PSF_CRD = "charmm_psf_crd"
    CHARMM_PSF_DCD = "charmm_psf_dcd"
    AMBER_PRMTOP_RST7 = "amber_prmtop_rst7"
    AMBER_PARM7_RST7 = "amber_parm7_rst7"
    AMBER_PRMTOP_MDCRD = "amber_prmtop_mdcrd"
    AMBER_PARM7_MDCRD = "amber_parm7_mdcrd"
    # A8 (BH-016): topology + static structure steps (new for prmtop/top)
    AMBER_PRMTOP_PDB = "amber_prmtop_pdb"
    AMBER_PARM7_PDB = "amber_parm7_pdb"
    GROMACS_TOP_PDB = "gromacs_top_pdb"
    GROMACS_ITP_PDB = "gromacs_itp_pdb"
    GROMACS_TPR_TRR = "gromacs_tpr_trr"
    # g1: topology + trajectory for text GROMACS topologies
    GROMACS_TOP_XTC = "gromacs_top_xtc"
    GROMACS_ITP_XTC = "gromacs_itp_xtc"
    GROMACS_GRO = "gromacs_gro"  # A-07 (3.3): topology-free GRO fallback
    # dm1 audit (L4/L5): a topology with a trajectory of another engine's
    # format (frame 0), done outside BioID in dm1 (plan v8 frame-0 rewrite)
    CHARMM_PSF_XTC = "charmm_psf_xtc"
    CHARMM_PSF_TRR = "charmm_psf_trr"
    CHARMM_PSF_NC = "charmm_psf_nc"
    CHARMM_PSF_COOR = "charmm_psf_coor"  # NAMD binary coordinates
    AMBER_PRMTOP_DCD = "amber_prmtop_dcd"
    AMBER_PRMTOP_TRR = "amber_prmtop_trr"
    GROMACS_TOP_TRR = "gromacs_top_trr"
    GROMACS_TOP_DCD = "gromacs_top_dcd"
    GROMACS_ITP_TRR = "gromacs_itp_trr"
    LAMMPS_DATA = "lammps_data"
    PDB = "pdb"
    MMCIF_GEMMI = "mmcif_gemmi"


# LAMMPS .data atom styles tried in order when the file's own "# <style>"
# comment does not parse (deposits vary in their Masses/Atoms columns)
_LAMMPS_ATOM_STYLES: tuple[str | None, ...] = (
    None,  # trust the file's own "Atoms # <style>" declaration first
    "id resid type q x y z",  # full
    "id resid type x y z",    # molecular
    "id type q x y z",        # charge
    "id type x y z",          # atomic
)


def _rank_pdb_candidates(files: list[Path]) -> Path:
    """A-16 (red-team 3.3): prefer structure-like PDBs over time-AVERAGED ones.

    Plain sorted()[0] picked 'average.pdb' over 'structure.pdb' — the very
    file the loader warns breaks coordinate work. Deterministic total order:
    structure/model-like stems first, 'average'-named last, name tie-break.
    """
    def _key(p: Path):
        n = p.name.lower()
        s = p.stem.lower()
        good = any(k in s for k in ("structure", "model", "frame", "start", "min", "conf"))
        bad_avg = "average" in n
        return (bad_avg, not good, n)
    return sorted(files, key=_key)[0]


# topology/trajectory pairings that get atom-count probed before the Universe
# build (static text coordinate sources are checked by the build itself)
_PROBE_PAIRS: dict["LoadStrategy", tuple[str, str]] = {
    LoadStrategy.CHARMM_PSF_DCD: ("psf", "dcd"),
    LoadStrategy.AMBER_PRMTOP_NC: ("prmtop", "nc"),
    LoadStrategy.AMBER_PARM7_NC: ("parm7", "nc"),
    LoadStrategy.AMBER_PRMTOP_XTC: ("prmtop", "xtc"),
    LoadStrategy.AMBER_PARM7_XTC: ("parm7", "xtc"),
    LoadStrategy.AMBER_PRMTOP_MDCRD: ("prmtop", "mdcrd"),
    LoadStrategy.AMBER_PARM7_MDCRD: ("parm7", "mdcrd"),
    LoadStrategy.GROMACS_TPR_TRR: ("tpr", "trr"),
    LoadStrategy.GROMACS_TOP_XTC: ("top", "xtc"),
    LoadStrategy.GROMACS_ITP_XTC: ("itp", "xtc"),
}

# dm1 audit (L4/L5): cross-engine topology + trajectory pairings
# (strategy -> (topology key, trajectory key, MDAnalysis trajectory format))
_CROSS_ENGINE_PAIRS: dict["LoadStrategy", tuple[str, str, str]] = {
    LoadStrategy.CHARMM_PSF_XTC: ("psf", "xtc", "XTC"),
    LoadStrategy.CHARMM_PSF_TRR: ("psf", "trr", "TRR"),
    LoadStrategy.CHARMM_PSF_NC: ("psf", "nc", "NCDF"),
    LoadStrategy.CHARMM_PSF_COOR: ("psf", "coor", "NAMDBIN"),
    LoadStrategy.AMBER_PRMTOP_DCD: ("prmtop", "dcd", "DCD"),
    LoadStrategy.AMBER_PRMTOP_TRR: ("prmtop", "trr", "TRR"),
    LoadStrategy.GROMACS_TOP_TRR: ("top", "trr", "TRR"),
    LoadStrategy.GROMACS_TOP_DCD: ("top", "dcd", "DCD"),
    LoadStrategy.GROMACS_ITP_TRR: ("itp", "trr", "TRR"),
}
_PROBE_PAIRS.update({s: (t, j) for s, (t, j, _f) in _CROSS_ENGINE_PAIRS.items()
                     if j != "coor"})  # NAMD binary: checked by the build


def _matching_pair(bundle, selected: dict, topo_key: str, traj_key: str):
    """dm1 audit (L3): the closest-named topology/trajectory pair of the
    bundle whose atom counts agree, when the selected pair's do not; None
    when the selected pair matches, the bundle has no alternative, or no
    alternative matches (the caller then probes and reports as before)."""
    topologies = _get_files_by_ext(bundle, f".{topo_key}")
    trajectories = _get_files_by_ext(bundle, f".{traj_key}")
    if len(topologies) * len(trajectories) <= 1:
        return None
    counts: dict = {}

    def n_atoms(path):
        if path not in counts:
            counts[path] = _topology_n_atoms(_prmtop_with_atom_types(path) or path, topo_key) \
                if topo_key in ("prmtop", "parm7") else _topology_n_atoms(path, topo_key)
        return counts[path]

    current = (selected.get(topo_key), selected.get(traj_key))
    n = n_atoms(current[0]) if current[0] is not None else None
    if n is not None and match_atoms(n, current[1]).ok:
        return None
    for topo, traj in _ranked_pairs(topologies, trajectories):
        if (topo, traj) == current:
            continue
        n = n_atoms(topo)
        if n is not None and match_atoms(n, traj).ok:
            if topo_key in ("prmtop", "parm7"):
                topo = _prmtop_with_atom_types(topo) or topo
            return topo, traj
    return None


def _sniff_coordinate_format(path: Path) -> str | None:
    """dm1 audit (L10): the format a coordinate file's CONTENT has when its
    suffix says otherwise: NetCDF/HDF5 ("NCDF") or PDB text ("PDB"); None
    when nothing is recognised (the suffix decides, as before)."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError:
        return None
    if head[:3] == b"CDF" or head[:4] == b"\x89HDF":
        return "NCDF"
    if b"\0" not in head:
        lines = head.decode("latin-1").splitlines()[:60]
        if sum(ln.startswith(("ATOM  ", "HETATM")) for ln in lines) >= 3:
            return "PDB"
    return None


def _amber_netcdf_universe(topology: Path, nc: Path) -> Universe:
    """AMBER topology + NetCDF coordinates. MDAnalysis reads AMBER NetCDF
    trajectories only; an AMBER NetCDF *restart* (Conventions AMBERRESTART,
    e.g. min2.rst.nc of figshare/29716145) has the same coordinates
    variable without a frame axis and is read here directly (dm1 audit L10)."""
    try:
        return Universe(str(topology), str(nc), topology_format="PRMTOP", format="NCDF")
    except (TypeError, ValueError) as exc:  # MDAnalysis raises TypeError on the convention
        if "AMBER" not in str(exc):
            raise
        import numpy as np
        from scipy.io import netcdf_file
        with netcdf_file(str(nc), "r", mmap=False) as f:
            conv = f.Conventions.decode() if isinstance(f.Conventions, bytes) else str(f.Conventions)
            if "AMBERRESTART" not in conv:
                raise
            xyz = np.array(f.variables["coordinates"].data, dtype=np.float32)
            box = None
            if "cell_lengths" in f.variables and "cell_angles" in f.variables:
                box = np.concatenate([f.variables["cell_lengths"].data,
                                      f.variables["cell_angles"].data]).astype(np.float32)
        u = Universe(str(topology), topology_format="PRMTOP")
        if xyz.reshape(-1, 3).shape[0] != u.atoms.n_atoms:
            raise _GateFailure("atom_count_mismatch",
                               f"{nc.name}: {xyz.reshape(-1, 3).shape[0]} atoms, topology {u.atoms.n_atoms}")
        u.load_new(xyz.reshape(1, -1, 3), format="memory")
        if box is not None:
            u.dimensions = box
        return u


#: dm1 audit (L2): topology files that can stand alone, best first
_TOPOLOGY_ONLY_ORDER = ("psf", "prmtop", "parm7", "top", "itp")

#: dm1 audit (L9): coordinate sources for a ParmEd-read AMBER topology, in
#: preference order (MDAnalysis format; None = inferred from the suffix)
_PARMED_COORDINATES = ((".rst7", "RESTRT"), (".inpcrd", "RESTRT"), (".restrt", "RESTRT"),
                       (".nc", "NCDF"), (".mdcrd", "TRJ"), (".xtc", None), (".dcd", None),
                       (".pdb", None))


def _amber_topology_as_psf(prmtop: Path) -> Path:
    """dm1 audit (L9): ParmEd reads chamber (CHARMM force field in AMBER
    format) topologies, which MDAnalysis refuses; the topology is written as
    a private PSF (atoms, residues, bonds, masses, charges in the same atom
    order, so the deposit's coordinate files still apply)."""
    import parmed
    out = Path(tempfile.mkdtemp(prefix="bat3_parmed_")) / (prmtop.stem + ".psf")
    try:
        parmed.amber.LoadParm(str(prmtop)).save(str(out), format="psf")
    except Exception as exc:
        raise _GateFailure("parmed_conversion_failed",
                           f"ParmEd could not read {prmtop.name}: {exc}") from exc
    return out


_GMX = os.environ.get("BAT3_GMX", "gmx")
_GMX_TIMEOUT_S = 600


def _tpr_to_pdb_with_gmx(tpr: Path) -> Path:
    """dm1 audit (L1): GROMACS writes the run input as PDB with CONECT
    records of every topology bond (coordinates, names, residues, chains;
    masses and charges are not carried). The PDB sits next to a private
    temporary copy, never in the deposit's input directory."""
    out_dir = Path(tempfile.mkdtemp(prefix="bat3_gmx_"))
    out = out_dir / (tpr.stem + ".pdb")
    proc = subprocess.run(
        [_GMX, "-quiet", "editconf", "-f", str(tpr), "-o", str(out), "-conect"],
        capture_output=True, text=True, timeout=_GMX_TIMEOUT_S, input="0\n")
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise _GateFailure("gmx_conversion_failed",
                           f"gmx editconf could not read {tpr.name}: {' | '.join(tail)}")
    return out


def _stem_affinity(a: Path, b: Path) -> int:
    """Shared leading characters of two file stems (case-insensitive)."""
    x, y = a.stem.lower(), b.stem.lower()
    n = 0
    while n < min(len(x), len(y)) and x[n] == y[n]:
        n += 1
    return n


def _ranked_pairs(topologies: list[Path], trajectories: list[Path], limit: int = 8):
    """dm1 audit (L3): topology/trajectory pairs, closest file stems first.
    Deposits holding several systems were paired alphabetically
    (BrafDimer.prmtop + BrafMonomer.nc, Cx46.psf + Cx50.dcd, P1 + P10)."""
    pairs = [(t, j) for t in topologies for j in trajectories]
    pairs.sort(key=lambda tj: (-_stem_affinity(*tj), tj[0].name, tj[1].name))
    return pairs[:limit]


def gromacs_include_dir() -> str:
    """GROMACS's own share/gromacs/top, for the #include lines of a deposited
    .top/.itp that the deposit does not carry (amber99sb-ildn.ff, oplsaa.ff,
    gromos*.ff, ...). MDAnalysis looks in /usr/local/gromacs/share/gromacs/top/
    by default; the worker image's GROMACS (dm1 audit L1) installs to
    /usr/share/gromacs/top, so these includes were never found (dm2: 22 runs
    fell back to the .gro alone). Files next to the topology still win: the
    ITP parser tries the topology's own directory first."""
    candidates = [*(os.environ.get("GMXLIB") or "").split(":")]
    if os.environ.get("GMXDATA"):
        candidates.append(os.path.join(os.environ["GMXDATA"], "top"))
    candidates += ["/usr/share/gromacs/top", "/usr/local/gromacs/share/gromacs/top"]
    for d in candidates:
        if d and os.path.isdir(d):
            return d.rstrip("/") + "/"
    return "/usr/local/gromacs/share/gromacs/top/"


# standalone topology parse per _PROBE_PAIRS key (atom-count probe and the
# solvent-stripped trajectory retry); MDAnalysis maps a bare .top to the
# AMBER parser, so GROMACS text topologies need the ITP format explicitly
_TOPOLOGY_PARSE_KWARGS = {
    "parm7": dict(topology_format="PRMTOP"),
    "prmtop": dict(topology_format="PRMTOP"),
    "psf": {},
    "tpr": dict(tpr_resid_from_one=True),
    "top": dict(topology_format="ITP", tpr_resid_from_one=True,
                include_dir=gromacs_include_dir()),
    "itp": dict(topology_format="ITP", tpr_resid_from_one=True,
                infer_system=True, include_dir=gromacs_include_dir()),
}


class _GateFailure(Exception):
    """Post-build load-gate rejection carrying a structured error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class FileValidation:
    ok: bool
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    selected_files: dict[str, Path] = field(default_factory=dict)
    # e.g., {"tpr": Path("..."), "gro": Path("...")}


@dataclass
class LoadAttempt:
    strategy: LoadStrategy
    status: str = "attempting"  # attempting, success, failed
    used_files: list[str] = field(default_factory=list)
    error_code: str = ""
    error_message: str = ""
    traceback: str = ""
    timestamp: str = ""
    universe: Universe | None = None


@dataclass
class LoadingResult:
    success: bool
    universe: Universe | None = None
    final_strategy: LoadStrategy | None = None
    attempts: list[LoadAttempt] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scale_report: dict | None = None


def _get_files_by_ext(bundle: InputBundle, ext: str) -> list[Path]:
    """Return files matching extension (case-insensitive suffix)."""
    ext_lower = ext.lower()
    return [f.path for f in bundle.files if f.path.suffix.lower() == ext_lower]


def validate_for_strategy(bundle: InputBundle, strategy: LoadStrategy) -> FileValidation:
    """Validate files for a given loading strategy."""
    warnings: list[str] = []
    errors: list[str] = []
    selected_files: dict[str, Path] = {}

    match strategy:
        case LoadStrategy.GROMACS_TPR:
            tpr_files = _get_files_by_ext(bundle, ".tpr")
            if len(tpr_files) == 0:
                errors.append("No .tpr files found")
            elif len(tpr_files) == 1:
                selected_files["tpr"] = tpr_files[0]
            else:
                warnings.append("multiple_tpr_files")
                # Pick alphabetically first
                sorted_tpr = sorted(tpr_files, key=lambda p: p.name)
                selected_files["tpr"] = sorted_tpr[0]

        case LoadStrategy.GROMACS_TPR_GRO:
            tpr_files = _get_files_by_ext(bundle, ".tpr")
            gro_files = _get_files_by_ext(bundle, ".gro")
            
            if len(tpr_files) == 0:
                errors.append("No .tpr files found")
            elif len(tpr_files) == 1:
                selected_files["tpr"] = tpr_files[0]
            else:
                warnings.append("multiple_tpr_files")
                sorted_tpr = sorted(tpr_files, key=lambda p: p.name)
                selected_files["tpr"] = sorted_tpr[0]
            
            if len(gro_files) == 0:
                errors.append("No .gro files found")
            elif len(gro_files) == 1:
                selected_files["gro"] = gro_files[0]
            else:
                warnings.append("multiple_gro_files")
                sorted_gro = sorted(gro_files, key=lambda p: p.name)
                selected_files["gro"] = sorted_gro[0]

        case LoadStrategy.GROMACS_TOP_GRO:
            top_files = _get_files_by_ext(bundle, ".top")
            gro_files = _get_files_by_ext(bundle, ".gro")
            
            if len(top_files) == 0:
                errors.append("No .top files found")
            elif len(top_files) == 1:
                selected_files["top"] = top_files[0]
            else:
                warnings.append("multiple_top_files")
                sorted_top = sorted(top_files, key=lambda p: p.name)
                selected_files["top"] = sorted_top[0]
            
            if len(gro_files) == 0:
                errors.append("No .gro files found")
            elif len(gro_files) == 1:
                selected_files["gro"] = gro_files[0]
            else:
                warnings.append("multiple_gro_files")
                sorted_gro = sorted(gro_files, key=lambda p: p.name)
                selected_files["gro"] = sorted_gro[0]

        case LoadStrategy.GROMACS_ITP_GRO:
            itp_files = _get_files_by_ext(bundle, ".itp")
            gro_files = _get_files_by_ext(bundle, ".gro")
            
            if len(itp_files) == 0:
                errors.append("No .itp files found")
            elif len(itp_files) == 1:
                selected_files["itp"] = itp_files[0]
            else:
                warnings.append("multiple_itp_files")
                sorted_itp = sorted(itp_files, key=lambda p: p.name)
                selected_files["itp"] = sorted_itp[0]
            
            if len(gro_files) == 0:
                errors.append("No .gro files found")
            elif len(gro_files) == 1:
                selected_files["gro"] = gro_files[0]
            else:
                warnings.append("multiple_gro_files")
                sorted_gro = sorted(gro_files, key=lambda p: p.name)
                selected_files["gro"] = sorted_gro[0]

        case LoadStrategy.AMBER_PRMTOP_NC:
            prmtop_files = _get_files_by_ext(bundle, ".prmtop")
            nc_files = _get_files_by_ext(bundle, ".nc")
            
            if len(prmtop_files) == 0:
                errors.append("No .prmtop files found")
            elif len(prmtop_files) == 1:
                selected_files["prmtop"] = prmtop_files[0]
            else:
                warnings.append("multiple_prmtop_files")
                sorted_prmtop = sorted(prmtop_files, key=lambda p: p.name)
                selected_files["prmtop"] = sorted_prmtop[0]
            
            if len(nc_files) == 0:
                errors.append("No .nc files found")
            elif len(nc_files) == 1:
                selected_files["nc"] = nc_files[0]
            else:
                warnings.append("multiple_nc_files")
                sorted_nc = sorted(nc_files, key=lambda p: p.name)
                selected_files["nc"] = sorted_nc[0]

        case LoadStrategy.AMBER_PARM7_NC:
            parm7_files = _get_files_by_ext(bundle, ".parm7")
            nc_files = _get_files_by_ext(bundle, ".nc")
            
            if len(parm7_files) == 0:
                errors.append("No .parm7 files found")
            elif len(parm7_files) == 1:
                selected_files["parm7"] = parm7_files[0]
            else:
                warnings.append("multiple_parm7_files")
                sorted_parm7 = sorted(parm7_files, key=lambda p: p.name)
                selected_files["parm7"] = sorted_parm7[0]
            
            if len(nc_files) == 0:
                errors.append("No .nc files found")
            elif len(nc_files) == 1:
                selected_files["nc"] = nc_files[0]

        case LoadStrategy.AMBER_PRMTOP_XTC:
            prmtop_files = _get_files_by_ext(bundle, ".prmtop")
            xtc_files = _get_files_by_ext(bundle, ".xtc")
            
            if len(prmtop_files) == 0:
                errors.append("No .prmtop files found")
            elif len(prmtop_files) == 1:
                selected_files["prmtop"] = prmtop_files[0]
            else:
                warnings.append("multiple_prmtop_files")
                sorted_prmtop = sorted(prmtop_files, key=lambda p: p.name)
                selected_files["prmtop"] = sorted_prmtop[0]
            
            if len(xtc_files) == 0:
                errors.append("No .xtc files found")
            elif len(xtc_files) == 1:
                selected_files["xtc"] = xtc_files[0]
            else:
                warnings.append("multiple_xtc_files")
                sorted_xtc = sorted(xtc_files, key=lambda p: p.name)
                selected_files["xtc"] = sorted_xtc[0]

        case LoadStrategy.AMBER_PARM7_XTC:
            parm7_files = _get_files_by_ext(bundle, ".parm7")
            xtc_files = _get_files_by_ext(bundle, ".xtc")

            if len(parm7_files) == 0:
                errors.append("No .parm7 files found")
            elif len(parm7_files) == 1:
                selected_files["parm7"] = parm7_files[0]
            else:
                warnings.append("multiple_parm7_files")
                sorted_parm7 = sorted(parm7_files, key=lambda p: p.name)
                selected_files["parm7"] = sorted_parm7[0]

            if len(xtc_files) == 0:
                errors.append("No .xtc files found")
            elif len(xtc_files) == 1:
                selected_files["xtc"] = xtc_files[0]
            else:
                warnings.append("multiple_xtc_files")
                sorted_xtc = sorted(xtc_files, key=lambda p: p.name)
                selected_files["xtc"] = sorted_xtc[0]

        case LoadStrategy.AMBER_PRMTOP_RST7 | LoadStrategy.AMBER_PARM7_RST7:
            topo_key = "prmtop" if strategy == LoadStrategy.AMBER_PRMTOP_RST7 else "parm7"
            topo_files = _get_files_by_ext(bundle, f".{topo_key}")
            if len(topo_files) == 0:
                errors.append(f"No .{topo_key} files found")
            else:
                selected_files[topo_key] = sorted(topo_files, key=lambda p: p.name)[0]
                if len(topo_files) > 1:
                    warnings.append(f"multiple_{topo_key}_files")
            # amber restart coordinates: any of the three suffix conventions
            rst7_files = _get_files_by_ext(bundle, ".rst7") or _get_files_by_ext(bundle, ".inpcrd") or _get_files_by_ext(bundle, ".restrt")
            if len(rst7_files) == 0:
                errors.append("No .rst7/.inpcrd/.restrt files found (AMBER restart coordinates)")
            else:
                selected_files["rst7"] = sorted(rst7_files, key=lambda p: p.name)[0]

        case LoadStrategy.AMBER_PRMTOP_MDCRD | LoadStrategy.AMBER_PARM7_MDCRD:
            topo_key = "prmtop" if strategy == LoadStrategy.AMBER_PRMTOP_MDCRD else "parm7"
            topo_files = _get_files_by_ext(bundle, f".{topo_key}")
            if len(topo_files) == 0:
                errors.append(f"No .{topo_key} files found")
            else:
                selected_files[topo_key] = sorted(topo_files, key=lambda p: p.name)[0]
                if len(topo_files) > 1:
                    warnings.append(f"multiple_{topo_key}_files")
            mdcrd_files = _get_files_by_ext(bundle, ".mdcrd")
            if len(mdcrd_files) == 0:
                errors.append("No .mdcrd files found")
            else:
                selected_files["mdcrd"] = sorted(mdcrd_files, key=lambda p: p.name)[0]
                if len(mdcrd_files) > 1:
                    warnings.append("multiple_mdcrd_files")

        case LoadStrategy.GROMACS_GRO:
            # A-07 (red-team 3.3): topology-free fallback — needs only the .gro
            gro_files = _get_files_by_ext(bundle, ".gro")
            if len(gro_files) == 0:
                errors.append("No .gro files found")
            else:
                selected_files["gro"] = sorted(gro_files, key=lambda p: p.name)[0]
                if len(gro_files) > 1:
                    warnings.append("multiple_gro_files")
        case LoadStrategy.LAMMPS_DATA:
            data_files = _get_files_by_ext(bundle, ".data")
            if len(data_files) == 0:
                errors.append("No .data files found (LAMMPS)")
            else:
                selected_files["data"] = sorted(data_files, key=lambda p: p.name)[0]
                if len(data_files) > 1:
                    warnings.append("multiple_data_files")

        case LoadStrategy.GROMACS_TPR_TRR:
            tpr_files = _get_files_by_ext(bundle, ".tpr")
            if len(tpr_files) == 0:
                errors.append("No .tpr files found")
            else:
                selected_files["tpr"] = sorted(tpr_files, key=lambda p: p.name)[0]
                if len(tpr_files) > 1:
                    warnings.append("multiple_tpr_files")
            trr_files = _get_files_by_ext(bundle, ".trr")
            if len(trr_files) == 0:
                errors.append("No .trr files found")
            else:
                selected_files["trr"] = sorted(trr_files, key=lambda p: p.name)[0]
                if len(trr_files) > 1:
                    warnings.append("multiple_trr_files")

        case LoadStrategy.GROMACS_TOP_XTC | LoadStrategy.GROMACS_ITP_XTC:
            topo_key = "top" if strategy == LoadStrategy.GROMACS_TOP_XTC else "itp"
            topo_files = _get_files_by_ext(bundle, f".{topo_key}")
            if len(topo_files) == 0:
                errors.append(f"No .{topo_key} files found")
            else:
                selected_files[topo_key] = sorted(topo_files, key=lambda p: p.name)[0]
                if len(topo_files) > 1:
                    warnings.append(f"multiple_{topo_key}_files")
            xtc_files = _get_files_by_ext(bundle, ".xtc")
            if len(xtc_files) == 0:
                errors.append("No .xtc files found")
            else:
                selected_files["xtc"] = sorted(xtc_files, key=lambda p: p.name)[0]
                if len(xtc_files) > 1:
                    warnings.append("multiple_xtc_files")

        case LoadStrategy.PDB:
            # B3 (BH-014 rest): .ent is PDB-format content (X03)
            pdb_files = (_get_files_by_ext(bundle, ".pdb")
                         + _get_files_by_ext(bundle, ".ent"))
            if len(pdb_files) == 0:
                errors.append("No .pdb files found")
            elif len(pdb_files) == 1:
                selected_files["pdb"] = pdb_files[0]
            else:
                warnings.append("multiple_pdb_files")
                selected_files["pdb"] = _rank_pdb_candidates(pdb_files)
            # Optional trajectory companion: time-averaged PDBs (e.g. MDDBR
            # average.pdb) break coordinate-based structure work; pairing with
            # the trajectory lets us source instantaneous frame positions.
            xtc_files = _get_files_by_ext(bundle, ".xtc")
            if len(xtc_files) == 1:
                selected_files["xtc"] = xtc_files[0]
            elif len(xtc_files) > 1:
                warnings.append("multiple_xtc_files")
                selected_files["xtc"] = sorted(xtc_files, key=lambda p: p.name)[0]

        case LoadStrategy.MMCIF_GEMMI:
            cif_files = _get_files_by_ext(bundle, ".cif")
            if len(cif_files) == 0:
                errors.append("No .cif files found")
            elif len(cif_files) == 1:
                selected_files["cif"] = cif_files[0]
            else:
                warnings.append("multiple_cif_files")
                sorted_cif = sorted(cif_files, key=lambda p: p.name)
                selected_files["cif"] = sorted_cif[0]

        case LoadStrategy.AMBER_PRMTOP_PDB | LoadStrategy.AMBER_PARM7_PDB:
            key = ".prmtop" if strategy == LoadStrategy.AMBER_PRMTOP_PDB else ".parm7"
            prmtop_files = _get_files_by_ext(bundle, key)
            pdb_files = _get_files_by_ext(bundle, ".pdb")
            if len(prmtop_files) == 0:
                errors.append(f"No {key} files found")
            else:
                selected_files[key.strip(".")] = sorted(prmtop_files, key=lambda p: p.name)[0]
            if len(pdb_files) == 0:
                errors.append("No .pdb files found")
            else:
                selected_files["pdb"] = sorted(pdb_files, key=lambda p: p.name)[0]

        case LoadStrategy.GROMACS_TOP_PDB | LoadStrategy.GROMACS_ITP_PDB:
            key = ".top" if strategy == LoadStrategy.GROMACS_TOP_PDB else ".itp"
            top_files = _get_files_by_ext(bundle, key)
            pdb_files = _get_files_by_ext(bundle, ".pdb")
            if len(top_files) == 0:
                errors.append(f"No {key} files found")
            else:
                selected_files[key.strip(".")] = sorted(top_files, key=lambda p: p.name)[0]
            if len(pdb_files) == 0:
                errors.append("No .pdb files found")
            else:
                selected_files["pdb"] = sorted(pdb_files, key=lambda p: p.name)[0]

        case LoadStrategy.CHARMM_PSF_PDB | LoadStrategy.CHARMM_PSF_CRD | LoadStrategy.CHARMM_PSF_DCD:
            psf_files = _get_files_by_ext(bundle, ".psf")
            if len(psf_files) == 0:
                errors.append("No .psf files found")
            elif len(psf_files) == 1:
                selected_files["psf"] = psf_files[0]
            else:
                warnings.append("multiple_psf_files")
                selected_files["psf"] = sorted(psf_files, key=lambda p: p.name)[0]

            # coordinate source for this strategy: pdb (structure) is required,
            # crd/dcd optional per strategy
            coord_ext = {
                LoadStrategy.CHARMM_PSF_PDB: "pdb",
                LoadStrategy.CHARMM_PSF_CRD: "crd",
                LoadStrategy.CHARMM_PSF_DCD: "dcd",
            }[strategy]
            coord_files = _get_files_by_ext(bundle, f".{coord_ext}")
            if len(coord_files) == 0:
                errors.append(f"No .{coord_ext} files found (CHARMM coordinate source)")
            elif len(coord_files) == 1:
                selected_files[coord_ext] = coord_files[0]
            else:
                warnings.append(f"multiple_{coord_ext}_files")
                selected_files[coord_ext] = sorted(coord_files, key=lambda p: p.name)[0]

        case LoadStrategy.DESMOND_CMS:
            cms = _get_files_by_ext(bundle, ".cms") + _get_files_by_ext(bundle, ".mae")
            if not cms:
                errors.append("No .cms/.mae file found")
            else:
                selected_files["cms"] = max(cms, key=lambda p: p.stat().st_size if p.exists() else 0)

        case LoadStrategy.TOPOLOGY_ONLY:
            topo = [f for key in _TOPOLOGY_ONLY_ORDER for f in _get_files_by_ext(bundle, f".{key}")]
            if not topo:
                errors.append("No topology file found")
            else:
                selected_files["topology"] = topo[0]

        case LoadStrategy.AMBER_PARMED:
            topo_files = _get_files_by_ext(bundle, ".prmtop") + _get_files_by_ext(bundle, ".parm7")
            coords = [(ext, f) for ext, _fmt in _PARMED_COORDINATES
                      for f in _get_files_by_ext(bundle, ext)]
            if not topo_files:
                errors.append("No .prmtop/.parm7 files found")
            elif not coords:
                errors.append("No coordinate file for the AMBER topology")
            elif importlib.util.find_spec("parmed") is None:
                errors.append("parmed not installed")
            else:
                topo, coord = _ranked_pairs(topo_files, [f for _e, f in coords])[0]
                selected_files["prmtop"], selected_files["coordinates"] = topo, coord

        case LoadStrategy.GROMACS_TPR_GMX:
            tpr_files = _get_files_by_ext(bundle, ".tpr")
            if not tpr_files:
                errors.append("No .tpr files found")
            elif shutil.which(_GMX) is None:
                errors.append(f"{_GMX} (GROMACS) not installed")
            else:
                selected_files["tpr"] = sorted(tpr_files, key=lambda p: p.name)[0]

        case _ if strategy in _CROSS_ENGINE_PAIRS:
            topo_key, traj_key, _fmt = _CROSS_ENGINE_PAIRS[strategy]
            topo_files = _get_files_by_ext(bundle, f".{topo_key}")
            traj_files = _get_files_by_ext(bundle, f".{traj_key}")
            if not topo_files:
                errors.append(f"No .{topo_key} files found")
            if not traj_files:
                errors.append(f"No .{traj_key} files found")
            if topo_files and traj_files:
                selected_files[topo_key], selected_files[traj_key] = \
                    _ranked_pairs(topo_files, traj_files)[0]

        case _:
            errors.append(f"Unknown strategy: {strategy}")

    ok = len(errors) == 0
    return FileValidation(ok=ok, warnings=warnings, errors=errors, selected_files=selected_files)


def get_fallback_strategies(decision: LoadDecision, bundle: InputBundle) -> list[LoadStrategy]:
    """Return an ordered list of strategies to try based on the decision."""
    input_kind = decision.input_kind
    strategy = decision.selected_strategy

    # Build the initial ordered list based on strategy
    if input_kind == InputKind.GROMACS:
        if strategy == "TPR_ONLY":
            base_strategies = [
                LoadStrategy.GROMACS_TPR,
                LoadStrategy.GROMACS_TPR_GRO,
                LoadStrategy.GROMACS_TOP_GRO,
                LoadStrategy.GROMACS_ITP_GRO,
                LoadStrategy.GROMACS_TPR_TRR,
                LoadStrategy.GROMACS_TOP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_ITP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_GRO,  # dm2: topology-free tail, as A-07
            ]
        elif strategy == "TPR_GRO":
            base_strategies = [
                LoadStrategy.GROMACS_TPR_GRO,
                LoadStrategy.GROMACS_TPR,
                LoadStrategy.GROMACS_TOP_GRO,
                LoadStrategy.GROMACS_ITP_GRO,
                LoadStrategy.GROMACS_TPR_TRR,
                LoadStrategy.GROMACS_TOP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_ITP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_GRO,  # dm2: topology-free tail, as A-07
            ]
        elif strategy == "TOP_PDB":
            # A8 (BH-016): {top, pdb} without .gro — topology + structure
            base_strategies = [
                LoadStrategy.GROMACS_TOP_PDB,
                LoadStrategy.GROMACS_ITP_PDB,
                LoadStrategy.GROMACS_GRO,   # step 4: structure-alone tail
                LoadStrategy.PDB,           # (broken-include pins cross-kind)
            ]
        elif strategy == "ITP_PDB":
            base_strategies = [
                LoadStrategy.GROMACS_ITP_PDB,
                LoadStrategy.GROMACS_TOP_PDB,
                LoadStrategy.GROMACS_GRO,   # step 4: structure-alone tail
                LoadStrategy.PDB,
            ]
        elif strategy == "TOP_GRO":
            base_strategies = [
                LoadStrategy.GROMACS_TOP_GRO,
                LoadStrategy.GROMACS_ITP_GRO,
                LoadStrategy.GROMACS_TPR_GRO,
                LoadStrategy.GROMACS_TPR,
                LoadStrategy.GROMACS_TOP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_ITP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_GRO,  # A-07 topology-free tail
                LoadStrategy.PDB,          # A-07 cross-kind tail
            ]
        elif strategy in ("TOP_XTC", "ITP_XTC"):
            base_strategies = [LoadStrategy.GROMACS_TOP_XTC,
                               LoadStrategy.GROMACS_ITP_XTC]
            if strategy == "ITP_XTC":
                base_strategies.reverse()
        elif strategy == "TOP_TRAJ":  # dm1 audit (L4): .top/.itp + .trr/.dcd
            base_strategies = [LoadStrategy.GROMACS_TOP_TRR, LoadStrategy.GROMACS_TOP_DCD,
                               LoadStrategy.GROMACS_ITP_TRR]
        elif strategy == "ITP_GRO":
            base_strategies = [
                LoadStrategy.GROMACS_ITP_GRO,
                LoadStrategy.GROMACS_TOP_GRO,
                LoadStrategy.GROMACS_TPR_GRO,
                LoadStrategy.GROMACS_TPR,
                LoadStrategy.GROMACS_TPR_TRR,
                LoadStrategy.GROMACS_TOP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_ITP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_GRO,  # A-07 topology-free tail
                LoadStrategy.PDB,          # A-07 cross-kind tail
            ]
        else:
            # Default fallback for GROMACS
            base_strategies = [
                LoadStrategy.GROMACS_TPR,
                LoadStrategy.GROMACS_TPR_GRO,
                LoadStrategy.GROMACS_TOP_GRO,
                LoadStrategy.GROMACS_ITP_GRO,
                LoadStrategy.GROMACS_TPR_TRR,
                LoadStrategy.GROMACS_TOP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_ITP_PDB,   # A8: topology + structure
                LoadStrategy.GROMACS_GRO,  # A-07 topology-free tail
                LoadStrategy.PDB,          # A-07 cross-kind tail
            ]
    elif input_kind == InputKind.AMBER:
        # static/restart coordinates first, netCDF second, xtc/mdcrd last
        # (old chains had xtc first); new rst7/mdcrd strategies appended
        if strategy == "PRMTOP_MDCRD":
            base_strategies = [
                LoadStrategy.AMBER_PRMTOP_MDCRD,
                LoadStrategy.AMBER_PRMTOP_RST7,
                LoadStrategy.AMBER_PRMTOP_XTC,
                LoadStrategy.AMBER_PRMTOP_NC,
                LoadStrategy.AMBER_PRMTOP_PDB,   # A8: structure step
                LoadStrategy.AMBER_PARM7_MDCRD,
                LoadStrategy.AMBER_PARM7_RST7,
                LoadStrategy.AMBER_PARM7_XTC,
                LoadStrategy.AMBER_PARM7_NC,
                LoadStrategy.AMBER_PARM7_PDB,    # A8: structure step
            ]
        elif strategy == "PRMTOP_RST7":
            base_strategies = [
                LoadStrategy.AMBER_PRMTOP_RST7,
                LoadStrategy.AMBER_PRMTOP_MDCRD,
                LoadStrategy.AMBER_PRMTOP_XTC,
                LoadStrategy.AMBER_PRMTOP_NC,
                LoadStrategy.AMBER_PARM7_RST7,
                LoadStrategy.AMBER_PARM7_MDCRD,
                LoadStrategy.AMBER_PARM7_XTC,
                LoadStrategy.AMBER_PARM7_NC,
            ]
        elif strategy == "PRMTOP_PDB":
            # A8 (BH-016): {prmtop, pdb} — topology + static structure step.
            # W3.1 item 10: RST7/MDCRD in the chain — a {prmtop, rst7,
            # pdb} bundle previously never tried the restart file (the
            # restart is the physical frame; the PDB is the fallback).
            base_strategies = [
                LoadStrategy.AMBER_PRMTOP_RST7,
                LoadStrategy.AMBER_PRMTOP_MDCRD,
                LoadStrategy.AMBER_PRMTOP_PDB,
                LoadStrategy.AMBER_PARM7_RST7,
                LoadStrategy.AMBER_PARM7_MDCRD,
                LoadStrategy.AMBER_PARM7_PDB,
            ]
        elif strategy == "PARM7_PDB":
            base_strategies = [
                LoadStrategy.AMBER_PARM7_RST7,
                LoadStrategy.AMBER_PARM7_MDCRD,
                LoadStrategy.AMBER_PARM7_PDB,
                LoadStrategy.AMBER_PRMTOP_RST7,
                LoadStrategy.AMBER_PRMTOP_MDCRD,
                LoadStrategy.AMBER_PRMTOP_PDB,
            ]
        elif strategy == "PRMTOP_TRAJ":  # dm1 audit (L4): .prmtop + .dcd/.trr
            base_strategies = [LoadStrategy.AMBER_PRMTOP_DCD, LoadStrategy.AMBER_PRMTOP_TRR]
        else:  # PRMTOP_NC / PRMTOP_XTC (existing decisions, order preserved)
            base_strategies = [
                LoadStrategy.AMBER_PRMTOP_XTC,
                LoadStrategy.AMBER_PRMTOP_NC,
                LoadStrategy.AMBER_PRMTOP_MDCRD,
                LoadStrategy.AMBER_PRMTOP_RST7,
                LoadStrategy.AMBER_PRMTOP_PDB,   # A8: structure step
                LoadStrategy.AMBER_PARM7_XTC,
                LoadStrategy.AMBER_PARM7_NC,
                LoadStrategy.AMBER_PARM7_MDCRD,
                LoadStrategy.AMBER_PARM7_RST7,
                LoadStrategy.AMBER_PARM7_PDB,    # A8: structure step
            ]
    elif input_kind == InputKind.LAMMPS:
        base_strategies = [LoadStrategy.LAMMPS_DATA]
    elif input_kind == InputKind.CHARMM:
        # coordinate-source-first ordering; validation filtering below prunes
        # strategies whose files are absent
        if strategy == "PSF_CRD":
            base_strategies = [LoadStrategy.CHARMM_PSF_CRD, LoadStrategy.CHARMM_PSF_PDB, LoadStrategy.CHARMM_PSF_DCD]
        elif strategy == "PSF_DCD":
            base_strategies = [LoadStrategy.CHARMM_PSF_DCD, LoadStrategy.CHARMM_PSF_PDB, LoadStrategy.CHARMM_PSF_CRD]
        else:  # PSF_PDB (and PSF_ONLY honest-failure path)
            base_strategies = [LoadStrategy.CHARMM_PSF_PDB, LoadStrategy.CHARMM_PSF_CRD, LoadStrategy.CHARMM_PSF_DCD]
        # dm1 audit (L4/L5): a .psf with another engine's trajectory or a
        # NAMD binary .coor (validation prunes the absent ones)
        base_strategies += [LoadStrategy.CHARMM_PSF_COOR, LoadStrategy.CHARMM_PSF_XTC,
                            LoadStrategy.CHARMM_PSF_TRR, LoadStrategy.CHARMM_PSF_NC]
        # A8 follow-up (user condition): same structure-file-alone tail as
        # AMBER — a PSF that cannot parse must not sink a deposit whose
        # .pdb loads fine; the topology_ignored warning records the reason.
        base_strategies.append(LoadStrategy.PDB)
    elif input_kind == InputKind.PDB:
        if strategy == "PDB_SINGLE":
            base_strategies = [LoadStrategy.PDB]
        else:
            base_strategies = [LoadStrategy.PDB]
    elif input_kind == InputKind.DESMOND:
        base_strategies = [LoadStrategy.DESMOND_CMS]
    elif input_kind == InputKind.MMCIF:
        if strategy == "MMCIF_SINGLE":
            base_strategies = [LoadStrategy.MMCIF_GEMMI]
        else:
            base_strategies = [LoadStrategy.MMCIF_GEMMI]
    else:
        # Unknown input kind - try all strategies
        base_strategies = [
            LoadStrategy.GROMACS_TPR,
            LoadStrategy.GROMACS_TPR_GRO,
            LoadStrategy.GROMACS_TOP_GRO,
            LoadStrategy.GROMACS_ITP_GRO,
            LoadStrategy.GROMACS_TPR_TRR,
            LoadStrategy.AMBER_PRMTOP_RST7,
            LoadStrategy.AMBER_PRMTOP_MDCRD,
            LoadStrategy.AMBER_PRMTOP_XTC,
            LoadStrategy.AMBER_PRMTOP_NC,
            LoadStrategy.AMBER_PARM7_RST7,
            LoadStrategy.AMBER_PARM7_MDCRD,
            LoadStrategy.AMBER_PARM7_XTC,
            LoadStrategy.AMBER_PARM7_NC,
            LoadStrategy.CHARMM_PSF_PDB,
            LoadStrategy.CHARMM_PSF_CRD,
            LoadStrategy.CHARMM_PSF_DCD,
            LoadStrategy.GROMACS_GRO,  # A-07
            LoadStrategy.LAMMPS_DATA,
            LoadStrategy.PDB,
            LoadStrategy.MMCIF_GEMMI,
        ]

    # dm1 audit (L1): GROMACS' own reader right after MDAnalysis' .tpr parse
    if LoadStrategy.GROMACS_TPR in base_strategies and LoadStrategy.GROMACS_TPR_GMX not in base_strategies:
        base_strategies.insert(base_strategies.index(LoadStrategy.GROMACS_TPR) + 1,
                               LoadStrategy.GROMACS_TPR_GMX)

    # dm1 audit (L9): ParmEd as the last AMBER topology reader
    if input_kind == InputKind.AMBER:
        base_strategies.append(LoadStrategy.AMBER_PARMED)

    # A8 (BH-016): AMBER families keep a flat-PDB last resort — the
    # pre-A8 deposit path was flat PDB and silently lost the topology;
    # step 4 of the ladder keeps that floor but records topology_ignored.
    if input_kind == InputKind.AMBER:
        base_strategies.append(LoadStrategy.PDB)

    # dm1 audit (L2): the topology alone, as the very last rung of the
    # engine ladders (only when nothing with coordinates loaded)
    if input_kind in (InputKind.GROMACS, InputKind.AMBER, InputKind.CHARMM):
        base_strategies.append(LoadStrategy.TOPOLOGY_ONLY)

    # For GROMACS, AMBER and CHARMM, filter to only include strategies that
    # have validation ok=True (files may be absent; fallbacks try alternates)
    if input_kind in (InputKind.GROMACS, InputKind.AMBER, InputKind.CHARMM):
        filtered_strategies = []
        for strat in base_strategies:
            validation = validate_for_strategy(bundle, strat)
            # Include if ok=True (no errors), warnings are OK
            if validation.ok:
                filtered_strategies.append(strat)
        return filtered_strategies

    return base_strategies


def _load_mmcif_via_gemmi(cif_path: Path) -> Universe:
    """Load mmCIF via gemmi and build the Universe DIRECTLY from gemmi arrays.

    A-06 (red-team 3.4): the old route (`make_minimal_pdb` -> PDB text ->
    MDAnalysis) truncated multi-char chain IDs to their last column — chains
    AA and BA merged into one segment. No PDB round-trip: chain.name survives
    verbatim, positions/resids/elements are native, and bonds are recovered
    downstream by element-based guessing (post-3.2 repair), same as before.
    """
    try:
        import gemmi
    except ImportError:
        raise ImportError("gemmi is required for MMCIF_GEMMI strategy. Install with: pip install gemmi")
    import numpy as np
    from MDAnalysis.core.topology import Topology
    from MDAnalysis.core.topologyattrs import (
        Atomnames, Atomtypes, Elements, Resids, Resnames, Segids)

    st = gemmi.read_structure(str(cif_path))
    if len(st) == 0:
        raise RuntimeError("No models in mmCIF file")
    model = st[0]

    names: list[str] = []
    elements: list[str] = []
    positions: list[tuple[float, float, float]] = []
    atom_resindex: list[int] = []
    resnames: list[str] = []
    resids: list[int] = []
    residue_segindex: list[int] = []
    chain_names: list[str] = []

    for ci, chain in enumerate(model):
        chain_names.append(chain.name)
        for residue in chain:
            rindex = len(resnames)
            resnames.append(residue.name if residue.name else "UNK")
            resids.append(int(residue.seqid.num))
            residue_segindex.append(ci)
            for atom in residue:
                names.append(atom.name if atom.name else "X")
                elements.append(atom.element.name if atom.element else "X")
                positions.append((float(atom.pos.x), float(atom.pos.y), float(atom.pos.z)))
                atom_resindex.append(rindex)

    if not names:
        raise RuntimeError("No atoms in first model of mmCIF file")

    top = Topology(len(names), len(resnames), len(chain_names),
                   atom_resindex=atom_resindex,
                   residue_segindex=residue_segindex)
    top.add_TopologyAttr(Atomnames(names))
    top.add_TopologyAttr(Atomtypes(elements))   # element = type default
    top.add_TopologyAttr(Elements(elements))
    top.add_TopologyAttr(Resids(resids))
    top.add_TopologyAttr(Resnames(resnames))
    top.add_TopologyAttr(Segids(chain_names))
    u = Universe(top)
    u.load_new(np.array(positions, dtype=np.float32), format="memory")
    return u



def _load_lammps_data(data_path: Path) -> Universe:
    """Load a LAMMPS .data file, retrying common atom styles.

    Deposits vary in their Masses/Atoms columns; the file's own
    'Atoms # <style>' declaration is trusted first, then common styles.
    All failures are compiled into one sub-attempt record in the raised message.
    """
    failures: list[str] = []
    for style in _LAMMPS_ATOM_STYLES:
        try:
            if style is None:
                return Universe(str(data_path), format="DATA")
            return Universe(str(data_path), format="DATA", atom_style=style)
        except Exception as exc:
            label = style if style is not None else "<file-declared>"
            failures.append(f"{label}: {type(exc).__name__}: {exc}")
    raise RuntimeError(
        f"LAMMPS .data load failed for all atom styles: " + " | ".join(failures)
    )


def load_with_strategy(strategy: LoadStrategy, files: dict[str, Path], config: RunConfig) -> Universe:
    """Load a Universe using the specified strategy and files."""
    match strategy:
        case LoadStrategy.GROMACS_TPR:
            return Universe(str(files["tpr"]), tpr_resid_from_one=True, in_memory=True)
        case LoadStrategy.GROMACS_TPR_GRO:
            return Universe(str(files["tpr"]), str(files["gro"]), tpr_resid_from_one=True, in_memory=True)
        case LoadStrategy.GROMACS_TOP_GRO:
            return Universe(
                str(files["top"]), 
                str(files["gro"]), 
                topology_format="ITP", 
                tpr_resid_from_one=True, 
                in_memory=True,
                include_dir=gromacs_include_dir(),
            )
        case LoadStrategy.GROMACS_ITP_GRO:
            return Universe(
                str(files["itp"]), 
                str(files["gro"]), 
                topology_format="ITP", 
                tpr_resid_from_one=True, 
                in_memory=True,
                infer_system=True,
                include_dir=gromacs_include_dir(),
            )
        case LoadStrategy.GROMACS_GRO:
            # A-07 (red-team 3.3): names/resids from the .gro; bonds guessed
            # downstream by topology repair (element-based after 3.2), under
            # the periodic box (dm1 audit L7: the dm1 v5 coordinates tier).
            from .coordinates import mark_periodic_bond_guess
            u = Universe(str(files["gro"]))
            mark_periodic_bond_guess(u)
            return u
        case LoadStrategy.AMBER_PRMTOP_NC:
            return _amber_netcdf_universe(files["prmtop"], files["nc"])
        case LoadStrategy.AMBER_PARM7_NC:
            return _amber_netcdf_universe(files["parm7"], files["nc"])
        case LoadStrategy.AMBER_PRMTOP_XTC:
            return Universe(str(files["prmtop"]), str(files["xtc"]))
        case LoadStrategy.AMBER_PARM7_XTC:
            return Universe(str(files["parm7"]), str(files["xtc"]))
        case LoadStrategy.AMBER_PRMTOP_PDB | LoadStrategy.AMBER_PARM7_PDB:
            # A8 (BH-016): topology + static structure (prmtop carries
            # charges/types/bonds; pdb provides frame-0 coordinates).
            # W3.1 item 10: solvent-stripped prefix fallback inside.
            key = "prmtop" if "prmtop" in files else "parm7"
            return _topology_structure_universe(
                files[key], files["pdb"],
                dict(topology_format="PRMTOP", format="PDB"))
        case LoadStrategy.GROMACS_TOP_PDB:
            return _topology_structure_universe(
                files["top"], files["pdb"],
                dict(topology_format="ITP", tpr_resid_from_one=True,
                     in_memory=True, include_dir=gromacs_include_dir()))
        case LoadStrategy.GROMACS_ITP_PDB:
            return _topology_structure_universe(
                files["itp"], files["pdb"],
                dict(topology_format="ITP", tpr_resid_from_one=True,
                     in_memory=True, infer_system=True,
                     include_dir=gromacs_include_dir()))
        case LoadStrategy.CHARMM_PSF_PDB:
            return _topology_structure_universe(
                files["psf"], files["pdb"], dict(in_memory=True))
        case LoadStrategy.CHARMM_PSF_CRD:
            return Universe(str(files["psf"]), str(files["crd"]), in_memory=True)
        case LoadStrategy.CHARMM_PSF_DCD:
            # trajectory as frame-0 coordinate source; NOT in_memory — DCD files
            # can be GB-scale. Downstream consumes frame-0 positions only.
            u = Universe(str(files["psf"]), str(files["dcd"]))
            _ = u.trajectory[0]
            return u
        case LoadStrategy.AMBER_PRMTOP_RST7:
            # 2.10 needs explicit formats: prmtop via amber-aware TOPParser,
            # amber restart via RESTRT (no .rst7/.inpcrd suffix mapping in core)
            return Universe(
                str(files["prmtop"]), str(files["rst7"]),
                topology_format="PRMTOP", format="RESTRT",
            )
        case LoadStrategy.AMBER_PARM7_RST7:
            return Universe(
                str(files["parm7"]), str(files["rst7"]),
                topology_format="PRMTOP", format="RESTRT",
            )
        case LoadStrategy.AMBER_PRMTOP_MDCRD | LoadStrategy.AMBER_PARM7_MDCRD:
            topo = files["prmtop" if strategy == LoadStrategy.AMBER_PRMTOP_MDCRD else "parm7"]
            if _sniff_coordinate_format(files["mdcrd"]) == "NCDF":
                # dm1 audit (L10): a NetCDF trajectory deposited as .mdcrd
                return _amber_netcdf_universe(topo, files["mdcrd"])
            u = Universe(str(topo), str(files["mdcrd"]), topology_format="PRMTOP")
            _ = u.trajectory[0]
            return u
        case LoadStrategy.GROMACS_TPR_TRR:
            u = Universe(str(files["tpr"]), str(files["trr"]), tpr_resid_from_one=True)
            _ = u.trajectory[0]
            return u
        case LoadStrategy.GROMACS_TOP_XTC | LoadStrategy.GROMACS_ITP_XTC:
            key = "top" if "top" in files else "itp"
            u = Universe(str(files[key]), str(files["xtc"]),
                         **_TOPOLOGY_PARSE_KWARGS[key])
            _ = u.trajectory[0]
            return u
        case LoadStrategy.LAMMPS_DATA:
            return _load_lammps_data(files["data"])
        case LoadStrategy.PDB:
            src_pref = None
            try:
                import os
                src_pref = os.environ.get("LOADER_STRUCTURE_SOURCE", "trajectory")
            except Exception:
                src_pref = "trajectory"
            xtc = files.get("xtc")
            if src_pref == "trajectory" and xtc:
                try:
                    # A-05 (red-team 3.1): no in_memory=True — MDAnalysis used to
                    # copy EVERY frame into a MemoryReader (n_atoms*n_frames*12 B,
                    # OOM on 200k-atom x 5000-frame deposits) although only frame
                    # 0 is consumed. Stream the reader and keep frame 0 only.
                    u = Universe(str(files["pdb"]), str(xtc))
                    u.transfer_to_memory(start=0, stop=1)
                    # Realize frame-0 coordinates (instantaneous, not averaged)
                    _ = u.trajectory[0]
                    return u
                except Exception as exc:
                    # Any trajectory incompatibility: fall back to static PDB.
                    # A-05: this used to be a silent `except: pass`.
                    logging.getLogger(__name__).warning(
                        "pdb_xtc_pairing failed, falling back to static PDB: %s", exc)
            pdb_path = files["pdb"]
            if str(pdb_path).lower().endswith(".ent"):
                # B3 (X03): .ent carries PDB-format content but the suffix
                # defeats MDAnalysis' format inference
                return Universe(str(pdb_path), format="PDB", in_memory=True)
            return Universe(str(pdb_path), in_memory=True)
        case LoadStrategy.MMCIF_GEMMI:
            return _load_mmcif_via_gemmi(files["cif"])
        case LoadStrategy.DESMOND_CMS:
            from .desmond_cms import cms_universe
            return cms_universe(files["cms"])
        case LoadStrategy.TOPOLOGY_ONLY:
            from .coordinates import mark_coordinates_absent
            topo = files["topology"]
            u = Universe(str(topo), **_TOPOLOGY_PARSE_KWARGS.get(topo.suffix.lower().lstrip("."), {}))
            mark_coordinates_absent(u)
            return u
        case LoadStrategy.AMBER_PARMED:
            coord = files["coordinates"]
            fmt = dict(_PARMED_COORDINATES)[coord.suffix.lower()]
            u = Universe(str(_amber_topology_as_psf(files["prmtop"])), str(coord),
                         **({"format": fmt} if fmt else {}))
            _ = u.trajectory[0]
            return u
        case LoadStrategy.GROMACS_TPR_GMX:
            return load_with_strategy(LoadStrategy.PDB, {"pdb": _tpr_to_pdb_with_gmx(files["tpr"])},
                                      config)
        case _ if strategy in _CROSS_ENGINE_PAIRS:
            # dm1 audit (L4/L5): frame 0 of another engine's trajectory;
            # not in_memory (trajectories can be GB-scale)
            topo_key, traj_key, fmt = _CROSS_ENGINE_PAIRS[strategy]
            # dm1 audit (L10): a .coor that is PDB text (CHARMM/NAMD tools write both)
            fmt = _sniff_coordinate_format(files[traj_key]) or fmt
            u = Universe(str(files[topo_key]), str(files[traj_key]), format=fmt,
                         **_TOPOLOGY_PARSE_KWARGS.get(topo_key, {}))
            _ = u.trajectory[0]
            return u
        case _:
            raise ValueError(f"Unknown strategy: {strategy}")


# A8 (BH-041): topology + static-structure pairings whose abandonment on
# load failure earns a coordinate_source_ignored warning (S27 class).
_STATIC_PAIR_STRATEGIES = frozenset({
    LoadStrategy.GROMACS_TPR_GRO,
    LoadStrategy.GROMACS_TOP_GRO,
    LoadStrategy.GROMACS_ITP_GRO,
    LoadStrategy.AMBER_PRMTOP_RST7,
    LoadStrategy.AMBER_PARM7_RST7,
    LoadStrategy.AMBER_PRMTOP_MDCRD,
    LoadStrategy.AMBER_PARM7_MDCRD,
    LoadStrategy.AMBER_PRMTOP_PDB,
    LoadStrategy.AMBER_PARM7_PDB,
    LoadStrategy.GROMACS_TOP_PDB,
    LoadStrategy.GROMACS_ITP_PDB,
    LoadStrategy.CHARMM_PSF_PDB,
    LoadStrategy.CHARMM_PSF_CRD,
})


def _topology_n_atoms(path: Path, key: str | None = None) -> int | None:
    """Parse a topology to get its declared atom count; None on failure.

    Only used for _PROBE_PAIRS topologies; key (the _PROBE_PAIRS file key)
    selects the parser options (.top/.itp go through the ITP parser).
    """
    try:
        return Universe(str(path), **_TOPOLOGY_PARSE_KWARGS.get(key, {})).atoms.n_atoms
    except Exception:
        return None


def _normalise_atom_name(name) -> str:
    """H-name-normalised atom name for topology/structure comparison:
    PDB writes leading digits after the element ('1HB'), topologies
    usually append them ('HB1')."""
    s = str(name).strip().upper()
    if s and s[0].isdigit():
        s = s[1:] + s[0]
    return s


def _atom_names_match(topology_name, structure_name) -> bool:
    """Same atom in topology and structure: H-name-normalised equality, or
    (2026-11-21, mdval audit item 5) the PDB's four-character truncation of
    a longer topology name — CHARMM-GUI writes PSF 'DC210' as PDB 'DC21'
    (zenodo 7596011 fell back to PDB-only and lost the PSF masses/bonds)."""
    if _normalise_atom_name(topology_name) == _normalise_atom_name(structure_name):
        return True
    t = str(topology_name).strip().upper()
    s = str(structure_name).strip().upper()
    return len(s) == 4 and len(t) > 4 and t.startswith(s)


def _topology_structure_universe(top_path, pdb_path, build_kwargs):
    """W3.1 item 10 (A8): topology + static-structure build with the
    SOLVENT-STRIPPED PREFIX fallback.

    A structure file with FEWER atoms than the topology used to kill
    the whole pairing (M03: its PDB is exactly the first 9,519 of
    66,999 topology atoms — solvent stripped for deposition). When
    the structure's atoms are exactly the topology's first k atoms
    (per-index, H-name-normalised names), the topology prefix is
    merged with the structure's coordinates: bonds/charges/types/
    masses are kept for everything the deposit still describes."""
    u_str = Universe(str(pdb_path), in_memory=True)
    try:
        return Universe(str(top_path), str(pdb_path), **build_kwargs)
    except Exception as direct_exc:
        standalone_kwargs = {
            k: v for k, v in build_kwargs.items()
            if k in ("topology_format", "tpr_resid_from_one",
                     "infer_system")}
        try:
            u_top = Universe(str(top_path), **standalone_kwargs)
        except Exception:
            raise direct_exc
        k, n = len(u_str.atoms), len(u_top.atoms)
        if not (0 < k < n):
            raise direct_exc
        names_match = all(
            _atom_names_match(a, b)
            for a, b in zip(u_top.atoms[:k].names, u_str.atoms.names))
        if not names_match:
            raise direct_exc
        import numpy as np
        merged = _merge_subset(u_top, u_top.atoms[:k])
        merged.load_new(
            np.asarray(u_str.atoms.positions)[np.newaxis, :, :])
        return merged


_PRMTOP_FILLED: dict[str, Path | None] = {}


def _prmtop_sections(lines):
    """{flag: (first data line index, end index)} of an AMBER prmtop."""
    out, flag, start = {}, None, 0
    for i, ln in enumerate(lines):
        if ln.startswith("%FLAG"):
            if flag is not None:
                out[flag] = (start, i)
            flag, start = ln.split()[1], i + 2  # skip the %FORMAT line
    if flag is not None:
        out[flag] = (start, len(lines))
    return out


def _prmtop_with_atom_types(path) -> Path | None:
    """g1 (54 corpus entries, MDposit MD-A001AH family): prmtops whose
    AMBER_ATOM_TYPE section is present but BLANK. MDAnalysis' TOPParser
    splits it on whitespace, finds 0 types and rejects the whole file
    ("Length of types does not match number of atoms. Expect: 1077
    Have: 0") although charges, bonds and ATOMIC_NUMBER are intact.
    Returns a temporary copy with element symbols (from ATOMIC_NUMBER)
    as types, or None when the file needs no repair."""
    key = str(path)
    if key in _PRMTOP_FILLED:
        return _PRMTOP_FILLED[key]
    _PRMTOP_FILLED[key] = None
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    sec = _prmtop_sections(lines)
    if "AMBER_ATOM_TYPE" not in sec or "ATOMIC_NUMBER" not in sec:
        return None
    t0, t1 = sec["AMBER_ATOM_TYPE"]
    if any(ln.strip() for ln in lines[t0:t1]):
        return None
    try:
        from MDAnalysis.guesser.tables import Z2SYMB
    except ImportError:  # MDAnalysis < 2.8
        from MDAnalysis.topology.tables import Z2SYMB
    a0, a1 = sec["ATOMIC_NUMBER"]
    p0, _ = sec["POINTERS"]
    n_atoms = int(lines[p0].split()[0])
    zs = [int(z) for ln in lines[a0:a1] for z in ln.split()]
    if len(zs) != n_atoms:
        return None
    # extra points / virtual sites carry Z <= 0
    types = [Z2SYMB.get(z, "EP") if z > 0 else "EP" for z in zs]
    body = ["".join(f"{t:<4.4}" for t in types[i:i + 20])
            for i in range(0, len(types), 20)]
    out_dir = Path(tempfile.mkdtemp(prefix="bat3_prmtop_"))
    out = out_dir / Path(path).name
    out.write_text("\n".join(lines[:t0] + body + lines[t1:]) + "\n")
    _PRMTOP_FILLED[key] = out
    return out


def _merge_subset(u_top, atoms):
    """MDAnalysis Merge of a topology subset. GROMACS ITP dihedral types
    are tuples of uneven length that Merge cannot pack ("inhomogeneous
    shape", 16319 fixture); angle/dihedral/improper terms are not used
    downstream, so they are dropped and the merge retried."""
    from MDAnalysis import Merge
    try:
        return Merge(atoms)
    except ValueError:
        for attr in ("angles", "dihedrals", "impropers"):
            if hasattr(u_top, attr):
                u_top.del_TopologyAttr(attr)
        return Merge(atoms)


def _bond_length_median(u_top, idx, positions):
    """Median frame-0 length (A) of topology bonds inside the subset idx;
    None when the subset holds no bonds."""
    import numpy as np
    try:
        b = u_top.bonds.indices
    except Exception:
        return None
    if len(b) == 0:
        return None
    pos_of = np.full(len(u_top.atoms), -1)
    pos_of[idx] = np.arange(len(idx))
    b = b[(pos_of[b[:, 0]] >= 0) & (pos_of[b[:, 1]] >= 0)]
    if len(b) == 0:
        return None
    d = np.linalg.norm(positions[pos_of[b[:, 0]]] - positions[pos_of[b[:, 1]]],
                       axis=1)
    return float(np.median(d))


def _stripped_trajectory_universe(strategy, top_path, traj_path):
    """Topology + SOLVENT-STRIPPED trajectory (frame 0).

    MDposit serves trajectory.xtc with water and counter-ions removed
    while the deposited topology keeps the full solvated system (g1
    entry 9333: parm7 14,671 atoms, xtc 76 = the ligand). The atom-count
    probe rejected every such pairing and, with no static structure in
    the bundle, the whole run failed. The trajectory is matched against
    solvent-stripped subsets of the topology, in order:
      prefix      - the first k atoms, every later atom water or ion
      non_solvent - all atoms outside water and single-atom residues
      non_water   - all non-water atoms (structural ions kept)
    A candidate is accepted when its count equals the trajectory's and
    the median topology bond length in frame 0 is chemically plausible
    (0.9-1.9 A; a misaligned subset lands far outside). A subset without
    any bonds is accepted only as a prefix. Returns (universe, info)."""
    import numpy as np
    from ..molecules.instances import WATER_RESNAMES

    key = _PROBE_PAIRS[strategy][0]
    u_top = Universe(str(top_path), **_TOPOLOGY_PARSE_KWARGS.get(key, {}))
    frame0 = read_source_frame0(Path(traj_path))
    if frame0 is None:
        raise _GateFailure("rejected_atoms",
                           f"{Path(traj_path).name}: no topology-free reader")
    positions, dims = frame0
    n, k = len(u_top.atoms), len(positions)

    res = u_top.atoms.resindices
    resnames = np.array([str(r).upper() for r in u_top.residues.resnames])
    water = np.isin(resnames, sorted(WATER_RESNAMES))[res]
    ion = (np.bincount(res, minlength=len(u_top.residues)) == 1)[res]
    solvent = water | ion
    candidates = []
    if 0 < k < n and solvent[k:].all():
        candidates.append(("prefix", np.arange(k)))
    for name, keep in (("non_solvent", ~solvent), ("non_water", ~water)):
        idx = np.flatnonzero(keep)
        if len(idx) == k:
            candidates.append((name, idx))

    for name, idx in candidates:
        med = _bond_length_median(u_top, idx, positions)
        if med is None and name != "prefix":
            continue
        if med is not None and not 0.9 <= med <= 1.9:
            continue
        merged = _merge_subset(u_top, u_top.atoms[idx])
        merged.load_new(np.asarray(positions)[np.newaxis, :, :],
                        dimensions=dims)
        return merged, {"subset": name, "n_topology": n, "n_trajectory": k,
                        "bond_median_A": None if med is None else round(med, 3)}
    raise _GateFailure(
        "rejected_atoms",
        f"atom count mismatch: topology has {n} atoms, "
        f"{Path(traj_path).name} has {k} and matches no solvent-stripped "
        f"subset of the topology (tried {[c for c, _ in candidates] or 'none'})")


#: GitHub #12: an X-H bond in the structure coordinates (Angstrom); 4.5 u
#: admits hydrogen-mass-repartitioned topologies (H up to ~4 u).
_XH_BOND_RANGE = (0.8, 1.3)
_MAX_H_MASS = 4.5


def _hydrogen_rename(universe, u_str, i: int) -> bool:
    """GitHub #12: atom i is a hydrogen that the structure file only names
    differently (prmtop 'H2' vs mdtoolbelt PDB 'H1' in MRA): both names are
    hydrogen names in the same residue, and the coordinates the load attaches
    put it at X-H bond length from every topology bond partner — a misplaced
    hydrogen (swapped onto another heavy atom) still fails."""
    a, b = universe.atoms[i], u_str.atoms[i]
    if not (_normalise_atom_name(a.name).startswith("H")
            and _normalise_atom_name(b.name).startswith("H")):
        return False
    if str(a.resname).strip().upper() != str(b.resname).strip().upper():
        return False
    try:
        if float(a.mass) >= _MAX_H_MASS:
            return False
        partners = [bond.partner(a) for bond in a.bonds]
    except Exception:
        return False
    if not partners:
        return False
    lo, hi = _XH_BOND_RANGE
    for p in partners:
        d = float(np.linalg.norm(a.position - p.position))
        if not lo <= d <= hi:
            return False
    return True


def _check_topology_structure_names(universe, pdb_path) -> None:
    """W3.1 item 10 (A8): per-index atom-name check (H-name
    normalised) for topology+structure loads — the prmtop/pdb atom
    order was never checked, and a swapped residue loaded silently
    with wrong 3D/stereo. A mismatch raises a structured gate
    failure so the ladder falls on loudly instead."""
    try:
        u_str = Universe(str(pdb_path))
    except Exception:
        return  # structure unreadable on its own: nothing to check
    n = len(u_str.atoms)
    if n == 0 or n != universe.atoms.n_atoms:
        return
    for i, (a, b) in enumerate(
            zip(universe.atoms.names, u_str.atoms.names)):
        if not _atom_names_match(a, b) and not _hydrogen_rename(universe, u_str, i):
            raise _GateFailure(
                "structure_name_mismatch",
                f"topology/structure atom order mismatch at index {i}: "
                f"topology '{a}' vs structure '{b}' — loading would "
                f"attach wrong 3D/stereo coordinates")


# W3.1 item 10 (A8): topology + static-structure loads that get the
# per-index name check after the build.
_TOPOLOGY_STRUCTURE_NAME_CHECK = frozenset({
    LoadStrategy.GROMACS_TOP_PDB,
    LoadStrategy.GROMACS_ITP_PDB,
    LoadStrategy.AMBER_PRMTOP_PDB,
    LoadStrategy.AMBER_PARM7_PDB,
    LoadStrategy.CHARMM_PSF_PDB,
})


def _record_attempts(results: ResultsManager, attempts: list[LoadAttempt]) -> None:
    """Persist the attempt table (chosen pair + outcome codes + messages)."""
    attempt_dicts = []
    for a in attempts:
        ad = {
            "strategy": a.strategy.value,
            "status": a.status,
            "used_files": a.used_files,
            "timestamp": a.timestamp,
        }
        if a.error_code:
            ad["error_code"] = a.error_code
        if a.error_message:
            ad["error_message"] = a.error_message
        attempt_dicts.append(ad)
    results.set_data("loading/attempts", attempt_dicts)
    # A8 (BH-016/BH-041): the ladder record — strategy, outcome, reason
    # per step, directly readable in triage dumps.
    results.set_data("loading/ladder", [
        {
            "strategy": getattr(a.strategy, "value", a.strategy),
            "outcome": a.status,
            "reason": a.error_code or ("success" if a.status == "success"
                                       else ""),
            **({"error_message": a.error_message[:200]}
               if getattr(a, "error_message", None) else {}),
        } for a in attempts])


def summarize_load_failure(attempts: list, decision=None,
                           bundle=None) -> dict:
    """bughunt BH-014: user-facing reason from the attempt table.

    The pipeline's generic message ("No loading strategy succeeded after N
    attempts") hid every real cause: F07's atom-count 30 vs 36, X01's bz2
    EOFError, X02's UnicodeDecodeError, X06's invalid tpr. Ordered by
    informativeness: atom-count mismatch first (both counts in the message),
    then content gates, then the first real exception with a note about how
    many other strategies also failed.
    """
    # B3 (BH-014 rest): an UNKNOWN-kind deposit must name its REAL
    # problem instead of the first strategy's validation noise
    # ("No .tpr files found" for a dcd-only/xyz/gz deposit — F06/X07/S26).
    if (decision is not None and getattr(decision, "input_kind", None) is None
            and bundle is not None):
        recs = list(getattr(bundle, "files", []) or [])
        gz = [f.path.name for f in recs
              if f.path.name.lower().endswith(".gz")]
        if gz:
            return {
                "reason": "compressed_input",
                "message": (f"compressed input cannot be loaded directly "
                            f"({', '.join(gz)}); decompress and deposit "
                            f"the plain file"),
                "details": {"attempt_count": len(attempts),
                            "compressed_files": gz},
            }
        coords = [f.path.name for f in recs
                  if getattr(f, "role", "") in ("trajectory", "coordinate")]
        topologies = [f for f in recs
                      if getattr(f, "role", "") in ("topology", "structure")]
        if coords and not topologies:
            return {
                "reason": "missing_topology",
                "message": (f"found coordinate/trajectory file(s) "
                            f"({', '.join(coords)}) but no topology to "
                            f"interpret them — pair with .tpr, .psf, "
                            f".prmtop/.parm7 or .top + structure"),
                "details": {"attempt_count": len(attempts),
                            "unpaired_files": coords},
            }
        unknown_exts = sorted({f.path.suffix.lower() for f in recs
                               if getattr(f, "file_type", "") == "UNKNOWN"})
        if unknown_exts:
            return {
                "reason": "unsupported_extension",
                "message": (f"unsupported input extension(s) "
                            f"{', '.join(unknown_exts)} (files: "
                            f"{', '.join(f.path.name for f in recs)})"),
                "details": {"attempt_count": len(attempts),
                            "unsupported_extensions": unknown_exts},
            }

    failed = [a for a in attempts if getattr(a, "status", None) != "success"]
    if not attempts:
        return {
            "reason": "no_recognized_input_files",
            "message": ("No file combination in the input matched a "
                        "supported loading strategy (20 strategies tried)."),
            "details": {"attempt_count": 0},
        }

    def _summary(reason, attempt, extra=None):
        def _strategy_name(a):
            s = getattr(a, "strategy", "?")
            return getattr(s, "value", s)
        out = {
            "reason": reason,
            "message": getattr(attempt, "error_message", "") or reason,
            "details": {
                "attempt_count": len(attempts),
                "failed_strategies": [_strategy_name(a) for a in failed],
                **(extra or {}),
            },
        }
        if getattr(attempt, "error_code", None):
            out["details"]["error_code"] = attempt.error_code
        return out

    for a in failed:
        if getattr(a, "error_code", None) == "rejected_atoms":
            return _summary("atom_count_mismatch", a)
    for code, reason in (("empty_universe", "empty_universe"),
                         ("no_positions", "no_positions")):
        for a in failed:
            if getattr(a, "error_code", None) == code:
                return _summary(reason, a)
    for a in failed:
        if getattr(a, "error_code", None) == "load_exception":
            out = _summary("load_exception", a)
            others = len(failed) - 1
            if others > 0:
                out["message"] += f" ({others} other strategies also failed)"
            return out
    # structured failures only (gates/probes without an exception message)
    a = failed[0]
    return _summary(getattr(a, "error_code", None) or "unknown", a)


def load_simulation(
    decision: LoadDecision,
    bundle: InputBundle,
    config: RunConfig,
    results: ResultsManager
) -> LoadingResult:
    """Orchestrate loading a simulation with strategy cycling."""
    from datetime import timezone
    
    # Record decision
    results.set_data("loading/decision", decision.to_dict())
    
    # Get ordered fallback strategies
    strategies = get_fallback_strategies(decision, bundle)
    
    # Initialize result
    all_warnings: list[str] = []
    attempts: list[LoadAttempt] = []
    
    # (strategy, stripped): a trajectory pairing rejected for having FEWER
    # atoms than its topology is re-queued at the END as a solvent-stripped
    # retry, so it only rescues runs no other strategy could load
    queue = [(s, False) for s in strategies]
    qi = 0
    while qi < len(queue):
        strategy, stripped = queue[qi]
        qi += 1
        # Validate for this strategy
        validation = validate_for_strategy(bundle, strategy)
        
        if not validation.ok:
            # Validation failed - record attempt and continue
            attempt = LoadAttempt(
                strategy=strategy,
                status="failed",
                error_code="validation_failed",
                error_message="; ".join(validation.errors),
                timestamp=datetime.datetime.now(timezone.utc).isoformat(),
            )
            attempts.append(attempt)
            
            # Record attempt to results
            _record_attempts(results, attempts)
            
            continue
        
        # Merge validation warnings
        all_warnings.extend(validation.warnings)
        
        # Create attempt record
        used_files = [str(f) for f in validation.selected_files.values()]
        attempt = LoadAttempt(
            strategy=strategy,
            status="attempting",
            used_files=used_files,
            timestamp=datetime.datetime.now(timezone.utc).isoformat(),
        )

        # g1: a prmtop whose AMBER_ATOM_TYPE section is blank is parsed
        # from a copy with element-symbol types (attempt keeps the original)
        for key in ("prmtop", "parm7"):
            if key in validation.selected_files:
                filled = _prmtop_with_atom_types(validation.selected_files[key])
                if filled is not None:
                    validation.selected_files[key] = filled
                    note = ("prmtop_atom_types_filled: AMBER_ATOM_TYPE section "
                            "is blank; element symbols used as atom types")
                    if note not in all_warnings:
                        all_warnings.append(note)

        # atom-count probe for topology/trajectory pairings (before the
        # expensive Universe build; mdpc 'rejected_atoms' semantics)
        if strategy in _PROBE_PAIRS and not stripped:
            topo_key, traj_key = _PROBE_PAIRS[strategy]
            # dm1 audit (L3): with several topologies/trajectories in the
            # bundle, a mismatched pair falls on to the next-closest one
            _matched = _matching_pair(bundle, validation.selected_files, topo_key, traj_key)
            if _matched is not None:
                validation.selected_files[topo_key], validation.selected_files[traj_key] = _matched
                attempt.used_files = [str(f) for f in validation.selected_files.values()]
            topo_atoms = _topology_n_atoms(validation.selected_files[topo_key], topo_key)
            if topo_atoms is not None:
                probe = match_atoms(topo_atoms, validation.selected_files[traj_key])
                if not probe.ok:
                    attempt.status = "failed"
                    attempt.error_code = probe.error_code
                    attempt.error_message = probe.error_message
                    attempts.append(attempt)
                    # A8 (BH-016): trajectory atom-count mismatch must NEVER
                    # abort the run — warn and fall on to the structure
                    # step instead of silently dropping the trajectory.
                    all_warnings.append(
                        f"trajectory_ignored: {probe.error_message}")
                    if (probe.n_atoms_source or 0) < (probe.n_atoms_topology or 0):
                        # dm1 audit (L2): ahead of the topology-only rung,
                        # which stays the very last resort
                        last = next((i for i in range(qi, len(queue))
                                     if queue[i][0] == LoadStrategy.TOPOLOGY_ONLY), len(queue))
                        queue.insert(last, (strategy, True))
                    _record_attempts(results, attempts)
                    continue
                if probe.error_code == "probe_failed":
                    all_warnings.append(probe.error_message)

        try:
            # Try to load
            if stripped:
                topo_key, traj_key = _PROBE_PAIRS[strategy]
                universe, stripped_info = _stripped_trajectory_universe(
                    strategy, validation.selected_files[topo_key],
                    validation.selected_files[traj_key])
            else:
                universe = load_with_strategy(strategy, validation.selected_files, config)

            # Post-build success gates (mdpc executor). Deliberately NO protein
            # gate: bat3 catalogs every molecule, so solvent-only / empty-catalog
            # deposits are a valid success.
            if universe.atoms.n_atoms == 0:
                raise _GateFailure("empty_universe", "Universe built with zero atoms")
            # W3.1 item 10 (A8): per-index atom-name check (H-name
            # normalised) on topology+structure loads — a swapped
            # residue used to load silently with wrong 3D/stereo.
            if strategy in _TOPOLOGY_STRUCTURE_NAME_CHECK:
                _check_topology_structure_names(
                    universe, validation.selected_files["pdb"])
            try:
                positions = universe.atoms.positions
            except Exception as no_coords:  # NoDataError in MDAnalysis 2.x
                raise _GateFailure("no_positions", "Universe built without coordinates") from no_coords
            if positions is None or len(positions) == 0:
                raise _GateFailure("no_positions", "Universe built without coordinates")

            # Universal coordinate-scale guard (geometry-only detection; heals
            # nm/angstrom collapse for any strategy, codes per severity).
            scale_report = None
            if strategy == LoadStrategy.TOPOLOGY_ONLY:
                # dm1 audit (L2): placeholder coordinates, nothing to scale
                results.set_data("loading/coordinates_absent", True)
                all_warnings.append(
                    "topology_without_coordinates: no coordinate file could be used with the "
                    "topology (none in the input, or none matching its atoms); sequences and "
                    "chemistry come from the topology, structure searches and stereochemistry "
                    "are skipped")
            else:
                scale_report = run_scale_guard(universe, strategy, validation.selected_files)
                results.set_data("loading/scale_correction", scale_report.to_dict())
                if scale_report.warning_message:
                    all_warnings.append(scale_report.warning_message)

            # Success!
            attempt.status = "success"
            attempt.universe = universe
            
            attempts.append(attempt)
            
            # A8 (step 4 of the ladder): the usable system came from a
            # structure file ALONE while the bundle shipped a topology —
            # the run must carry the reason explicitly.
            if (strategy in (LoadStrategy.PDB, LoadStrategy.GROMACS_GRO)
                    and decision.input_kind in (InputKind.AMBER,
                                                InputKind.GROMACS,
                                                InputKind.CHARMM)):
                prev_fail = next((a for a in reversed(attempts)
                                  if a.status != "success"), None)
                reason = (prev_fail.error_message
                          if prev_fail is not None and
                          getattr(prev_fail, "error_message", None)
                          else "topology strategies exhausted")
                all_warnings.append(
                    f"topology_ignored: falling back to {strategy.value} "
                    f"without topology metadata ({reason[:160]})")

            if stripped:
                # the trajectory was used after all: replace the
                # trajectory_ignored note with what was actually dropped
                all_warnings[:] = [w for w in all_warnings
                                   if not w.startswith("trajectory_ignored")]
                all_warnings.append(
                    f"trajectory_solvent_stripped: {stripped_info['n_trajectory']} "
                    f"trajectory atoms matched the {stripped_info['subset']} subset "
                    f"of {stripped_info['n_topology']} topology atoms; "
                    f"{stripped_info['n_topology'] - stripped_info['n_trajectory']} "
                    "solvent/ion atoms absent from the deposit")
                results.set_data("loading/stripped_trajectory", stripped_info)

            # Record final results
            results.set_data("loading/success", True)
            results.set_data("loading/final_strategy", strategy.value)
            results.set_data("loading/warnings", all_warnings)
            
            # Record all attempts
            _record_attempts(results, attempts)
            
            return LoadingResult(
                success=True,
                universe=universe,
                final_strategy=strategy,
                attempts=attempts,
                warnings=all_warnings,
                scale_report=scale_report.to_dict() if scale_report is not None else None,
            )
            
        except _GateFailure as gate:
            # post-build gate rejected: structured outcome, try next strategy
            attempt.status = "failed"
            attempt.error_code = gate.code
            attempt.error_message = str(gate)

            logger.info(f"Strategy {strategy} rejected by gate {gate.code}: {gate}")

            attempts.append(attempt)
            _record_attempts(results, attempts)
            # Continue to next strategy

        except Exception as exc:
            # Load failed
            attempt.status = "failed"
            attempt.error_code = "load_exception"
            attempt.error_message = str(exc)
            attempt.traceback = traceback.format_exc()

            logger.exception(f"Strategy {strategy} failed: {exc}")

            # A8 (BH-041/S27): a topology+structure pair whose load fails
            # (e.g. TPR/GRO atom-count mismatch) was previously dropped
            # SILENTLY with the system continuing from the topology's own
            # coordinates. Record the abandonment as a warning.
            if strategy in _STATIC_PAIR_STRATEGIES:
                all_warnings.append(
                    f"coordinate_source_ignored: {strategy.value} failed "
                    f"({str(exc)[:160]}); continuing without that "
                    "coordinate source")

            attempts.append(attempt)
            
            # Record attempt to results
            _record_attempts(results, attempts)
            
            # Continue to next strategy
    
    # All strategies exhausted without success
    results.set_data("loading/success", False)
    results.set_data("loading/final_strategy", None)
    results.set_data("loading/warnings", all_warnings)
    # bughunt BH-014: persist the structured failure summary (reason,
    # message, which strategies failed) next to the attempt table
    results.set_data("loading/failure_summary",
                     summarize_load_failure(attempts, decision=decision,
                                            bundle=bundle))
    
    # Record all attempts
    _record_attempts(results, attempts)

    return LoadingResult(
        success=False,
        attempts=attempts,
        warnings=all_warnings,
    )

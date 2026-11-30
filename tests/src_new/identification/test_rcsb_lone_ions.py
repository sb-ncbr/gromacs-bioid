"""RCSB structure search answers HTTP 500 for an uploaded structure holding a
lone ion atom (dm2 osf/9yzjf, 2026-11-30: without its Na+ the same protein
returned 70 hits). The staged query drops single-atom non-polymer residues;
a file with nothing to drop is staged byte-identical."""
from __future__ import annotations

import hashlib
from pathlib import Path

from src_new.config.loader import RunConfig
from src_new.identification.resolvers._rcsb_search import without_lone_ions
from src_new.identification.resolvers.mmcif import MmCifResolver


def _pdb_atom(serial, name, resname, chain, resseq, x, elem, rec="ATOM  "):
    return (f"{rec}{serial:5d} {name:<4s} {resname:>3s} {chain}{resseq:4d}    "
            f"{x:8.3f}{20.0:8.3f}{30.0:8.3f}{1.0:6.2f}{0.0:6.2f}          {elem:>2s}\n")


GLY = [_pdb_atom(1, "N", "GLY", "S", 35, 1.0, "N"), _pdb_atom(2, "CA", "GLY", "S", 35, 2.0, "C"),
       _pdb_atom(3, "C", "GLY", "S", 35, 3.0, "C"), _pdb_atom(4, "O", "GLY", "S", 35, 4.0, "O")]
# the overflowed residue number of the real file (S12696)
NA = "ATOM   3719  NA  NA  S12696      72.440  19.250  29.700  1.00  0.00          Na  \n"


def test_lone_ion_dropped_from_pdb():
    out = without_lone_ions(("HEADER export\n" + "".join(GLY) + NA + "END\n").encode(), ".pdb")
    assert out.decode() == "HEADER export\n" + "".join(GLY) + "END\n"


def test_nothing_to_drop_is_byte_identical():
    raw = ("HEADER export\n" + "".join(GLY) + "END\n").encode()
    assert without_lone_ions(raw, ".pdb") is raw


def test_ca_only_residues_are_kept():
    ca = "".join(_pdb_atom(i, "CA", res, "A", i, float(i), "C")
                 for i, res in enumerate(("ALA", "GLY", "LYS"), 1))
    raw = (ca + "END\n").encode()
    assert without_lone_ions(raw, ".pdb") is raw


def test_an_ion_only_file_is_left_alone():
    raw = (NA + "END\n").encode()
    assert without_lone_ions(raw, ".pdb") is raw


CIF_HEAD = ("data_mock\n\nloop_\n" + "".join(f"_atom_site.{c}\n" for c in (
    "group_PDB", "id", "label_atom_id", "label_comp_id", "label_asym_id", "label_seq_id",
    "Cartn_x", "Cartn_y", "Cartn_z", "type_symbol", "label_alt_id", "pdbx_PDB_ins_code",
    "occupancy", "B_iso_or_equiv", "auth_seq_id", "auth_comp_id", "auth_asym_id",
    "auth_atom_id", "pdbx_PDB_model_num")))


def _cif_row(i, atom, comp, seq, elem):
    return f"ATOM {i} {atom} {comp} seg {seq} 1.000 2.000 3.000 {elem} . ? 1.00 0.00 {seq} {comp} seg {atom} 1\n"


def test_lone_ion_dropped_from_cif():
    rows = [_cif_row(1, "N", "GLY", 1, "N"), _cif_row(2, "CA", "GLY", 1, "C"),
            _cif_row(3, "CL", "CL", 2, "Cl")]
    out = without_lone_ions((CIF_HEAD + "".join(rows) + "#\n").encode(), ".cif").decode()
    assert out == CIF_HEAD + "".join(rows[:2]) + "#\n"


def test_staged_mmcif_query_has_no_lone_ion(tmp_path):
    cfg = RunConfig()
    cfg.pdb.use_deployment_file_access = True
    cfg.pdb.deployment_file_url = "https://bioid.example"
    cfg.pdb.adhoc_files_dir = str(tmp_path / "adhoc")
    q = tmp_path / "q.pdb"
    q.write_text("".join(GLY) + NA + "END\n")
    url = MmCifResolver(cfg)._stage_adhoc_url(str(q), ".pdb")
    staged = Path(cfg.pdb.adhoc_files_dir) / url.rsplit("/", 1)[1]
    assert "NA  NA" not in staged.read_text()
    assert url.endswith(hashlib.sha256(staged.read_bytes()).hexdigest() + ".pdb")

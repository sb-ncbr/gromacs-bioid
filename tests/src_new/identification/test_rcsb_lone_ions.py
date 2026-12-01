"""RCSB structure search answers HTTP 500 for an uploaded structure holding a
lone ion atom (dm2 osf/9yzjf, 2026-11-30: without its Na+ the same protein
returned 70 hits). The staged query drops single-atom non-polymer residues;
a file with nothing to drop is staged byte-identical."""
from __future__ import annotations

import hashlib
from pathlib import Path

from src_new.config.loader import RunConfig
from src_new.identification.resolvers._rcsb_search import rcsb_query_content
from src_new.identification.resolvers.mmcif import MmCifResolver


def _pdb_atom(serial, name, resname, chain, resseq, x, elem, rec="ATOM  "):
    return (f"{rec}{serial:5d} {name:<4s} {resname:>3s} {chain}{resseq:4d}    "
            f"{x:8.3f}{20.0:8.3f}{30.0:8.3f}{1.0:6.2f}{0.0:6.2f}          {elem:>2s}\n")


GLY = [_pdb_atom(1, "N", "GLY", "S", 35, 1.0, "N"), _pdb_atom(2, "CA", "GLY", "S", 35, 2.0, "C"),
       _pdb_atom(3, "C", "GLY", "S", 35, 3.0, "C"), _pdb_atom(4, "O", "GLY", "S", 35, 4.0, "O")]
# the overflowed residue number of the real file (S12696)
NA = "ATOM   3719  NA  NA  S12696      72.440  19.250  29.700  1.00  0.00          Na  \n"


def test_lone_ion_dropped_from_pdb():
    out = rcsb_query_content(("HEADER export\n" + "".join(GLY) + NA + "END\n").encode(), ".pdb")
    assert out.decode() == "HEADER export\n" + "".join(GLY) + "END\n"


def test_nothing_to_drop_is_byte_identical():
    raw = ("HEADER export\n" + "".join(GLY) + "END\n").encode()
    assert rcsb_query_content(raw, ".pdb") is raw


def test_ca_only_residues_are_kept():
    ca = "".join(_pdb_atom(i, "CA", res, "A", i, float(i), "C")
                 for i, res in enumerate(("ALA", "GLY", "LYS"), 1))
    raw = (ca + "END\n").encode()
    assert rcsb_query_content(raw, ".pdb") is raw


def test_an_ion_only_file_keeps_its_ion():
    # nothing else to search with; only its overflowed columns are repaired
    out = rcsb_query_content((NA + "END\n").encode(), ".pdb").decode()
    assert " NA  NA  S   1 " in out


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
    out = rcsb_query_content((CIF_HEAD + "".join(rows) + "#\n").encode(), ".cif").decode()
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


# GROMACS virtual-site dummy masses (g2 entry 2371): boron by mass, RCSB 500
LYS = [_pdb_atom(5, "NZ", "LYS", "A", 2, 5.0, "N"), _pdb_atom(6, "MN1", "LYS", "A", 2, 6.0, "B"),
       _pdb_atom(7, "MN2", "LYS", "A", 2, 7.0, "B"), _pdb_atom(8, "CE", "LYS", "A", 2, 8.0, "C")]
# a five-character name pushes the residue name one column right
MCG11 = "ATOM     41 MCG11 VAL A   5      90.350  86.500  52.100  1.00  0.00          B   \n"
MCG21 = "ATOM     42 MCG21 VAL A   5      91.250  86.500  51.890  1.00  0.00          B   \n"
VAL = [_pdb_atom(40, "CB", "VAL", "A", 5, 9.0, "C"), MCG11, MCG21, _pdb_atom(43, "CG1", "VAL", "A", 5, 10.0, "C")]


def test_dummy_masses_dropped_from_pdb():
    out = rcsb_query_content(("".join(GLY + LYS + VAL) + NA + "END\n").encode(), ".pdb").decode()
    assert out == "".join(GLY + [LYS[0], LYS[3], VAL[0], VAL[3]]) + "END\n"


def test_ligand_atom_named_m_is_kept():
    lig = [_pdb_atom(9, "MG", "XYZ", "B", 1, 1.0, "Mg", "HETATM"), _pdb_atom(10, "O1", "XYZ", "B", 1, 2.0, "O", "HETATM")]
    raw = ("".join(GLY + lig) + "END\n").encode()
    assert rcsb_query_content(raw, ".pdb") is raw


def test_dummy_masses_dropped_from_cif():
    rows = [_cif_row(1, "N", "LYS", 1, "N"), _cif_row(2, "MN1", "LYS", 1, "B"),
            _cif_row(3, "MN2", "LYS", 1, "B"), _cif_row(4, "NZ", "LYS", 1, "N")]
    out = rcsb_query_content((CIF_HEAD + "".join(rows) + "#\n").encode(), ".cif").decode()
    assert out == CIF_HEAD + rows[0] + rows[3] + "#\n"


# Overflowed PDB columns (dm2 zenodo 7013022, figshare 21737069): RCSB 500
OVER_RES = "ATOM   4344  N   MET S100000     124.430  67.670  48.800  1.00  0.00          N   \n"
OVER_RES_CA = "ATOM   4348  CA  MET S100000     123.280  67.720  49.780  1.00  0.00          C   \n"
OVER_NAME = "ATOM    343 HD111 LEU A  19      -9.487  -1.644  69.156  1.00  0.00          H   \n"


def test_overflowed_columns_are_rewritten_cleanly():
    from src_new.identification.resolvers._rcsb_search import _malformed_pdb_record
    raw = ("HEADER export\n" + "".join(GLY) + OVER_RES + OVER_RES_CA + OVER_NAME + "END\n").encode()
    out = rcsb_query_content(raw, ".pdb").decode().splitlines()
    atoms = [ln for ln in out if ln.startswith("ATOM")]
    assert not any(_malformed_pdb_record(ln) for ln in atoms)
    assert [ln[12:16].strip() for ln in atoms] == ["N", "CA", "C", "O", "N", "CA"]  # hydrogen left out
    assert [int(ln[22:26]) for ln in atoms] == [1, 1, 1, 1, 2, 2]  # per chain: S35 -> 1, S100000 -> 2
    assert [ln[21] for ln in atoms] == ["S", "S", "S", "S", "S", "S"]
    assert atoms[4][30:54] == " 124.430  67.670  48.800"


def test_clean_columns_are_left_alone():
    raw = ("HEADER export\n" + "".join(GLY + LYS[:1]) + "END\n").encode()
    assert rcsb_query_content(raw, ".pdb") is raw


def test_four_digit_residue_numbers_are_not_overflow():
    line = _pdb_atom(1, "CA", "ALA", "A", 9999, 1.0, "C")
    from src_new.identification.resolvers._rcsb_search import _malformed_pdb_record
    assert not _malformed_pdb_record(line)


# Martini box wider than 999.999 A (dm2 zenodo 3604139, BtuB beads): fused
# coordinate fields and a five-digit residue number -> RCSB 500; the clean
# query returned 200 with 1NQG (BtuB) on top
CG_BEADS = (
    "ATOM    282 SC1  TRP s9785     479.1901002.380  53.770  1.00  0.00          SC  \n"
    "ATOM    283 SC2  TRP s9785     480.1901003.380  54.770  1.00  0.00          SC  \n"
    "ATOM   2577  BB  PHE s10798     184.770 868.940  38.810  1.00  0.00          BB  \n"
)


def test_fused_coordinates_are_read_and_moved_to_the_centroid():
    from src_new.identification.resolvers._rcsb_search import _malformed_pdb_record
    out = rcsb_query_content(("HEADER export\n" + CG_BEADS + "END\n").encode(), ".pdb").decode()
    atoms = [ln for ln in out.splitlines() if ln.startswith("ATOM")]
    assert len(atoms) == 3 and not any(_malformed_pdb_record(ln) for ln in atoms)
    xyz = [tuple(float(ln[c:c + 8]) for c in (30, 38, 46)) for ln in atoms]
    assert all(abs(v) < 1000 for p in xyz for v in p)
    # shape kept: the two beads stay 1 A apart on every axis
    assert all(round(b - a, 3) == 1.0 for a, b in zip(xyz[0], xyz[1]))
    assert [int(ln[22:26]) for ln in atoms] == [1, 1, 2]


def test_size_check_reads_an_overflowed_query():
    """The size split read fixed columns of the overflowed text and raised
    "could not convert string to float" (mmcif_struct, zenodo 3604139)."""
    from src_new.identification.resolvers._rcsb_search import split_oversized_query
    beads = "".join(
        f"ATOM  {i:5d}  BB  ALA s{10000 + i}     {1.0 * i:7.3f}  0.000  0.000  1.00  0.00          BB  \n"
        for i in range(1, 1600))
    queries = split_oversized_query("HEADER export\n" + beads + "END\n", max_residues=1500)
    assert isinstance(queries, list)

"""GitHub #13: water segments are never resolved, and always get one local
identity hit (PubChem 962) — also when other segments are duplicates.

Live evidence (NMRlipids 777, run 4d35e6bb): two identical K+ segments made
member_to_rep non-empty, the A7 filter then dropped seg_2_TIP3 and water came
back 'not identified'; in all-unique systems water was instead resolved in
full (137 chemical candidates).
"""
from __future__ import annotations

import pytest

pytest.importorskip("MDAnalysis")
pytest.importorskip("rdkit")

from tests.src_new.pipeline_steps.test_identify_grouping_a7 import (  # noqa: E402
    _ctx, _ion_sigs, _run_identify, _small_sigs)


def _water_sigs(resname: str = "TIP3") -> dict:
    return {"generated": {"smiles": "O", "inchi_key": "XLYOFNOQVPJJNP-UHFFFAOYSA-N",
                          "molecular_formula": "H2O", "resname": resname,
                          "name_molecule": "water"}}


def _assert_water_hit(results, seg):
    rec = results.get_data(f"identifiers/{seg}/smiles/water_local")
    assert rec["hits"] == ["962"]
    assert rec["ident_type"] == "PUBCHEM_CID" and rec["hit_type"] == "identity"
    assert rec["signature_type"] == "smiles"


def test_water_kept_when_other_segments_are_duplicates(tmp_path):
    sigs = {"seg_3_POT": _ion_sigs("K"), "seg_5_POT": _ion_sigs("K"),
            "seg_0_POPC": _small_sigs("WTJKGGKOPKCXLL-VYOBOKEXSA-N"),
            "seg_2_TIP3": _water_sigs()}
    ctx, results, _ = _ctx(tmp_path, sigs)
    resolved = {c for inst in _run_identify(ctx) for c in inst.calls}
    assert "seg_2_TIP3" not in resolved
    assert resolved == {"seg_0_POPC", "seg_3_POT"}
    _assert_water_hit(results, "seg_2_TIP3")


def test_water_not_resolved_in_all_unique_system(tmp_path):
    sigs = {"seg_0_DOPC": _small_sigs("SNKAWJBJQDLSFF-NVKMUCNASA-N"),
            "seg_3_SOL": _water_sigs("SOL")}
    ctx, results, _ = _ctx(tmp_path, sigs)
    resolved = {c for inst in _run_identify(ctx) for c in inst.calls}
    assert resolved == {"seg_0_DOPC"}
    _assert_water_hit(results, "seg_3_SOL")


def test_water_only_system(tmp_path):
    ctx, results, _ = _ctx(tmp_path, {"W": _water_sigs()})
    assert not {c for inst in _run_identify(ctx) for c in inst.calls}
    _assert_water_hit(results, "W")


def test_identical_water_segments_share_one_representative(tmp_path):
    # dm2 failure analysis (F2): per-copy TIP3 segments (CHARMM-GUI) were
    # verified one by one and used the stage budget before the lipids
    sigs = {f"TIP3_{i}": _water_sigs() for i in range(1, 6)}
    sigs.update({"SOL_1": _water_sigs("SOL"), "SOL_2": _water_sigs("SOL"),
                 "seg_0_POPC": _small_sigs("WTJKGGKOPKCXLL-VYOBOKEXSA-N")})
    ctx, results, _ = _ctx(tmp_path, sigs)
    resolved = {c for inst in _run_identify(ctx) for c in inst.calls}
    assert resolved == {"seg_0_POPC"}
    for seg in sigs:
        if seg != "seg_0_POPC":
            _assert_water_hit(results, seg)
    assert results.get_data("identifiers/TIP3_1/_shared_with") is None
    assert {results.get_data(f"identifiers/TIP3_{i}/_shared_with") for i in range(2, 6)} == {"TIP3_1"}
    assert results.get_data("identifiers/SOL_1/_shared_with") is None
    assert results.get_data("identifiers/SOL_2/_shared_with") == "SOL_1"

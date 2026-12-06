"""AlphaFind rows pool with UniProt rows of the same accession (2026-12-05,
journal/polish2/alphafind_check.md): alone they formed structure-only groups
that never reached verification."""
from __future__ import annotations

from src_new.verification.dedup import RawHit, deduplicate_and_score, normalize_identifier
from src_new.verification.molecule_coverage import _derived_only


def raw(identifier, ident_type, resolver, score=90.0, hit_type="similarity"):
    return RawHit(identifier, ident_type, resolver, score, "MKT", "fasta", hit_type)


def test_alphafold_id_normalizes_to_accession():
    assert normalize_identifier("p69905", "ALPHAFOLD_ID") == "P69905"
    assert normalize_identifier("AF-P69905-F1", "ALPHAFOLD_ID") == "P69905"


def test_alphafind_row_joins_the_uniprot_group():
    groups = deduplicate_and_score([
        raw("P69905", "UNIPROT_ID", "blast_swissprot_protein"),
        raw("P69905", "ALPHAFOLD_ID", "alphafind_struct@sim", 60.0),
    ], structure_mode="tiebreak")
    assert list(groups) == [("P69905", "UNIPROT_ID")]
    meta = groups[("P69905", "UNIPROT_ID")]
    assert "alphafind_struct" in meta["source_resolvers"]
    assert meta["structure_corroborated"]


def test_alphafind_never_raises_the_score_in_tiebreak_mode():
    alone = deduplicate_and_score([raw("P69905", "UNIPROT_ID", "blast_swissprot_protein")],
                                  structure_mode="tiebreak")[("P69905", "UNIPROT_ID")]
    pooled = deduplicate_and_score([
        raw("P69905", "UNIPROT_ID", "blast_swissprot_protein"),
        raw("P69905", "ALPHAFOLD_ID", "alphafind_struct", 100.0, "identity"),
    ], structure_mode="tiebreak")[("P69905", "UNIPROT_ID")]
    assert pooled["consensus_score"] == alone["consensus_score"]
    assert pooled["belief"] == alone["belief"]


def test_alphafind_alone_stays_structure_only():
    groups = deduplicate_and_score([raw("Q9XYZ1", "ALPHAFOLD_ID", "alphafind_struct@sim")],
                                   structure_mode="tiebreak")
    meta = groups[("Q9XYZ1", "UNIPROT_ID")]
    assert meta["source_resolvers"] == ["alphafind_struct"]


def test_alphafind_does_not_lift_a_derived_hit():
    assert _derived_only({"blast_uniref50", "alphafind_struct"})
    assert not _derived_only({"blast_uniref50", "blast_swissprot_protein"})
    assert not _derived_only({"alphafind_struct"})

"""Ranking a molecule's verified hits by the share of it they explain
(src_new/verification/molecule_coverage.py, 2026-12-01)."""
from __future__ import annotations

import random

from src_new.verification.models import VerifiedHit
from src_new.verification.molecule_coverage import (
    chain_sequences, explained_share, order_by_molecule)

AA = "ACDEFGHIKLMNPQRSTVWY"


def seq(n: int, seed: int) -> str:
    rnd = random.Random(seed)
    return "".join(rnd.choice(AA) for _ in range(n))


def mutate(s: str, every: int) -> str:
    return "".join(("W" if c != "W" else "A") if i % every == 0 else c for i, c in enumerate(s))


def hit(identifier, ident_type="PDB_ID", verified=True):
    return VerifiedHit(identifier=identifier, ident_type=ident_type, database="x", resolver_score=100.0,
                       similarity_score=100.0, annotation_quality_score=None, final_confidence=80.0,
                       supporting_evidence_count=1, is_verified=verified)


HEAVY, B2M, PEPTIDE = seq(276, 1), seq(99, 2), seq(10, 3)
HLA = {"A": HEAVY, "B": B2M, "C": PEPTIDE}
RECORDS = {"P61769": [B2M], "1A1O": [HEAVY, B2M, PEPTIDE], "P01889": [HEAVY]}


def records(identifier, ident_type):
    return RECORDS.get(identifier, [])


def ids(hits):
    return [h.identifier for h in hits]


def test_a_single_chain_record_no_longer_heads_a_complex():
    """HLA (g2 entry 132): beta-2-microglobulin, 26% of the molecule, was #1."""
    hits = [hit("P61769", "UNIPROT_ID"), hit("1A1O"), hit("P01889", "UNIPROT_ID"), hit("Q1", verified=False)]
    out = order_by_molecule(hits, {}, HLA, records)
    # both single-chain records explain less than 75% of the complex entry
    # (0.26 and 0.72): after it, in their own order; unverified stays after
    assert ids(out) == ["1A1O", "P61769", "P01889", "Q1"]
    share = {h.identifier: h.explained_share for h in out}
    assert share["1A1O"] > 0.95 and 0.2 < share["P61769"] < 0.3


def test_near_equivalent_complexes_keep_their_order():
    """ACE2-RBD (g2 2105): 0.85 vs 0.97 of the molecule is comparable, so the
    evidence order stands (the 90% variant swapped them and lost the
    annotated structure)."""
    a, b = seq(300, 4), seq(200, 5)
    chains = {"A": a, "B": b}
    recs = {"8VQR": [a[:255], b], "7C8J": [a, mutate(b, 40)]}
    out = order_by_molecule([hit("8VQR"), hit("7C8J")], {}, chains, lambda i, t: recs[i])
    assert ids(out) == ["8VQR", "7C8J"]


def test_a_homodimer_keeps_its_protein_first():
    a = seq(150, 6)
    out = order_by_molecule([hit("P1", "UNIPROT_ID"), hit("2XYZ")], {}, {"A": a, "B": a},
                            lambda i, t: {"P1": [a], "2XYZ": [a]}[i])
    assert ids(out) == ["P1", "2XYZ"]
    assert out[0].explained_share > 0.99


def test_nucleosome_complex_before_one_histone():
    histones = [seq(n, 10 + i) for i, n in enumerate((135, 102, 129, 125))]
    chains = {c: histones[i % 4] for i, c in enumerate("ABCDEFGH")}
    recs = {"Q71DI3": [histones[0]], "P62805": [histones[1]], "2ARO": histones}
    out = order_by_molecule([hit("Q71DI3", "UNIPROT_ID"), hit("P62805", "UNIPROT_ID"), hit("2ARO")],
                            {}, chains, lambda i, t: recs[i])
    assert ids(out)[0] == "2ARO"


def test_derived_only_hits_rank_after_primary_ones():
    """Rule 2 (r3), also for a molecule of one chain."""
    sources = {("P2", "UNIPROT_ID"): {"sifts_uniprot", "blast_uniref50@sim"},
               ("P3", "UNIPROT_ID"): {"blast_uniprot", "sifts_uniprot"}}
    hits = [hit("P2", "UNIPROT_ID"), hit("P3", "UNIPROT_ID")]
    assert ids(order_by_molecule(hits, sources, {"A": seq(50, 7)}, records)) == ["P3", "P2"]


def test_unmeasured_hits_and_failures_keep_their_place():
    def broken(identifier, ident_type):
        raise RuntimeError("fetch failed")
    hits = [hit("P61769", "UNIPROT_ID"), hit("CHEMBL1", "CHEMBL_ID"), hit("1A1O")]
    assert ids(order_by_molecule(hits, {}, HLA, broken)) == ["P61769", "CHEMBL1", "1A1O"]
    assert all(h.explained_share is None for h in hits)


def test_chain_sequences_and_share_helpers():
    gen = {"fasta_resname_protein[A]": ">A\nMKV\nLLA", "fasta_map_protein[A]": "MKVLLAG",
           "fasta_map_protein[B]": "GGG", "smiles": "C"}
    assert chain_sequences(gen) == {"A": "MKVLLAG", "B": "GGG"}
    assert explained_share({"A": HEAVY}, []) is None

"""Ranking verified hits of a molecule of several chains by how much of the
molecule they explain.

A record matches one chain or several: a UniProt entry describes one
protein, a PDB entry may hold the whole complex. Verification measured each
record against the molecule as "how much of the RECORD is found", so in an
HLA complex beta-2-microglobulin (chain B, 99 of 385 residues) scored as
high as the complex entry 1A1O and, being an asserted identity, ranked
first. The explained share is the other direction:

    share = sum over chains of len(chain) * identity * coverage(chain)
            / sum over chains of len(chain)

with identity/coverage from the verification's local alignment of each
chain against the record's best-matching sequence (alignment.py).

Order (verified hits only; the rest keep their places after them):
  1. a hit explaining less than SHARE_TOLERANCE of the best-explaining
     hit's share ranks after the hits that explain a comparable share
     (relative, not binned: near-equivalent complexes keep the order below);
  2. within each group, a hit only derived sources reported (UniRef50
     cluster representatives, SIFTS mappings) ranks after hits a primary
     search found;
  3. then the order the hits had (_fidelity_order_key).
Molecules of one chain get step 2 only. A hit whose share cannot be measured
(not a sequence record, sequence unavailable) stays in the first group.

Evaluated on a large set of annotated systems, this raised UniProt top-1
accuracy from 93.37 to 95.28 and PDB top-1 from 98.47 to 98.75, with top-5 and
top-10 up for both and small molecules unchanged; the UniProt annotations that
lost rank 1 name the smaller partner of a complex. Tolerances of 0.75 and 0.67
gave nearly the same result.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from .alignment import local_identity_coverage

logger = logging.getLogger(__name__)

SHARE_TOLERANCE = 0.75
#: Hits measured per molecule (the scoring step and the results page read the first ten).
MEASURED_TOP = 30
#: Sources that only map or cluster: a hit they alone reported ranks after
#: hits a primary search found (rule 2).
DERIVED_SOURCES = frozenset({"blast_uniref50", "sifts_uniprot"})
SEQUENCE_TYPES = frozenset({"UNIPROT_ID", "SWISSPROT_ID", "PDB_ID"})
_CHAIN_PREFIXES = ("fasta_map_protein[", "fasta_map_nucleic[",
                   "fasta_resname_protein[", "fasta_resname_nucleic[")


def chain_sequences(generated: dict) -> dict[str, str]:
    """{chain: sequence} from a segment's per-chain FASTA signatures (the
    sequence-mapped one first, the residue-name one when that is all)."""
    out: dict[str, str] = {}
    for prefix in _CHAIN_PREFIXES:
        for key, value in (generated or {}).items():
            if key.startswith(prefix) and isinstance(value, str):
                seq = "".join(ln.strip() for ln in value.splitlines() if not ln.startswith(">"))
                if seq:
                    out.setdefault(key.split("[", 1)[1].rstrip("]"), seq)
    return out


def explained_share(chains: dict[str, str], record_seqs: list[str]) -> Optional[float]:
    """Share of the molecule's residues the record explains (0-1), or None."""
    seqs = [s for s in record_seqs or [] if s]
    total = sum(len(c) for c in chains.values())
    if not seqs or not total:
        return None
    explained = 0.0
    for chain in chains.values():
        best = 0.0
        for rec in seqs:
            got = local_identity_coverage(chain, rec)
            if got is not None:
                best = max(best, got[0] * got[1])
        explained += best * len(chain)
    return explained / total


def _derived_only(sources) -> bool:
    # AlphaFind (pooled into UniProt rows by accession) is structure
    # corroboration, not a primary search: it does not lift a derived hit.
    names = {str(s).split("@", 1)[0] for s in sources or ()} - {"alphafind_struct"}
    return bool(names) and names <= DERIVED_SOURCES


def order_by_molecule(hits: list, sources: dict, chains: dict[str, str],
                      record_sequences: Callable[[str, str], list[str]],
                      deadline: Optional[float] = None) -> list:
    """Re-order verified hits (fidelity-ordered, verified first) as the module
    docstring describes; sets hit.explained_share on the measured ones.

    sources: {(identifier, ident_type): resolver names that reported it}.
    record_sequences(identifier, ident_type) -> the record's sequences.
    deadline: time.monotonic() value after which no more records are
    measured (the unmeasured keep their group, rule 3 decides).
    """
    n_verified = 0
    while n_verified < len(hits) and hits[n_verified].is_verified:
        n_verified += 1
    verified, rest = list(hits[:n_verified]), list(hits[n_verified:])
    if not verified:
        return list(hits)

    def derived(h) -> int:
        return 1 if _derived_only(sources.get((h.identifier, h.ident_type))) else 0

    if len(chains) < 2:
        return sorted(verified, key=derived) + rest

    head, tail = verified[:MEASURED_TOP], verified[MEASURED_TOP:]
    for h in head:
        if h.ident_type not in SEQUENCE_TYPES:
            continue
        if deadline is not None and time.monotonic() > deadline:
            break
        try:
            h.explained_share = explained_share(chains, record_sequences(h.identifier, h.ident_type))
        except Exception as exc:  # a measurement never fails verification
            logger.debug("explained share of %s failed: %s", h.identifier, exc)
    shares = [h.explained_share for h in head if h.explained_share is not None]
    best = max(shares) if shares else None

    def group(h) -> int:
        s = h.explained_share
        return 0 if s is None or not best or s >= SHARE_TOLERANCE * best else 1

    ordered = sorted(enumerate(head), key=lambda ih: (group(ih[1]), derived(ih[1]), ih[0]))
    return [h for _, h in ordered] + tail + rest

"""Verification manager for BioID v2 pipeline."""

from __future__ import annotations

import dataclasses
import math
import re
from typing import TYPE_CHECKING

import logging

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..config.loader import RunConfig
    from ..results.results_manager import ResultsManager

from .base import VerificationWorker, SignatureFetcher, AnnotationQualityScorer, TransientFetchError
from .dedup import RawHit, collect_hits, deduplicate_and_score, merge_inchikey_hits, BELIEF_RHO, BELIEF_KAPPA
from ..identification.supplementary import SUPPLEMENTARY_RESOLVERS
from .fetchers.compound_fetcher import inchikey_cids_offline, resolve_cids_offline
from .models import VerifiedHit, VerificationScore, AnnotationQuality, similarity_meets_floor

_SEQUENCE_SIG_TAGS = ("residue_sequence",)
_STRUCTURE_SIG_TAGS = ("pdb_protein", "pdb_nucleic", "ca_only_pdb")


# D-08 (F-track): evidence families that could report each ident-type
# class, used only when `verification.belief_source_normalize` is enabled.
# chemical: pubchem-structure, inchikey, pubchem-formula, chembl-structure,
#   lipidmaps (5); uniprot-family: uniprot-seq + foldseek-struct (2);
# pdb: rcsb-seq + rcsb-struct (2); alphafold/alphafind: own sources (1);
# ncbi: nr-seq + nt-seq (2); everything else conservatively 1.
_N_POSSIBLE_SOURCES = {
    "chemical": 5, "uniprot": 2, "pdb": 2, "alphafold": 1,
    "alphafind": 1, "ncbi": 2, "other": 1,
}


def _normalize_family_belief(n_families: int, family: str) -> float:
    """D-08 F-track: belief as the fraction of reportable evidence
    families actually seen (B = 100 * n_seen / n_possible)."""
    n_possible = _N_POSSIBLE_SOURCES.get(family, 1)
    return min(100.0, 100.0 * max(0, n_families) / max(1, n_possible))


def _equivalence_class_id(ident_type: str, identifier: str,
                          signature_type: str | None,
                          canonical_signature: str | None,
                          donor: VerificationScore | None) -> str:
    """v3.142 Phase 4: visual-collapse class id for ONE hit.

    Same verified structure => same class id, regardless of which database
    record (or resolver) proposed it — presentation owns the collapse;
    rows/order/counts are never changed by this (per plan):
      - chemical: candidate skeleton-fp hex (the fp already computed for
        the F7 Tanimoto; same value), prefixed "skeleton:"
      - sequence-verified: round(identity×coverage, 2), prefixed "align:"
      - structure-verified: round(TM, 2), prefixed "tm:"
      - element: the element symbol, prefixed "element:"
      - fallback (no proof): the record itself ("record:{type}:{id}")
    Computed from keys already threaded to the manager (V-36 doctrine:
    no new results keys needed). The chemical class id uses fp_to_hex of
    the candidate's skeleton fp — the same hex the F7 Tanimoto compares
    against the molecule's stored skeleton signature ("skelfp:v1:<hex>").
    """
    if ident_type in CHEMICAL_IDENT_TYPES and canonical_signature:
        try:
            cand_mol = from_smiles(canonical_signature)
            fp = _skel_fp(cand_mol)
            if fp is not None:
                key = "skeleton:" + _fp_to_hex(fp)
                # D-05: tier-2 content discriminator — DPPC and DMPC share
                # a skeleton (tier-1 1.0) but are different compounds; the
                # class id must not collapse them.
                t2 = _t2key(cand_mol)
                if t2:
                    key += "#t2:" + t2
                return key
        except Exception:
            pass  # fall through to record-level id
    if ident_type == "ELEMENT":
        return f"element:{identifier}"
    # Red-team batch-4 (D-06): classes are keyed on the REFERENCE CONTENT
    # that produced the score (workers emit details['ref_seq_sha1']) — never
    # on a rounded alignment/TM bucket. The old align:/tm: classes collapsed
    # unrelated records sharing only a score (all structure hits were tm:0.0
    # under the fetcher-routing bug, forming one giant class). Two records
    # pointing at the SAME reference sequence/structure now share a class
    # regardless of their alignment score.
    if donor is not None:
        ref_sha = (donor.details or {}).get("ref_seq_sha1")
        if ref_sha:
            return f"seqref:{ref_sha}"
    return f"record:{ident_type}:{identifier}"


# v3.142 (Phase 3): confidence formula version for results provenance.
# Bump whenever the composition changes so old-run comparisons have an
# explicit version marker (stored in verification/_meta).
# v3.143.1 (W3.3 item 2): annotation scorers return None (UNKNOWN) on
# remote-fetch failure / budget-incompleteness instead of degraded real
# scores (85-floors / 0.0); None re-weights the blend over measured terms.
CONFIDENCE_FORMULA_VERSION = "v3.144.0"


def normalize_weights(w_resolver: float, w_similarity: float,
                      w_annotation: float) -> tuple[float, float, float]:
    """Normalize confidence term weights by their sum (v3.142 Phase 3).

    Users may supply un-normalized weights in the run config (e.g. 0.5/0.5/0.5);
    the composition must stay a weighted average bounded by the term range, so
    the RAW user values are divided by their sum at use-time. Sanitizing:
    non-finite or negative weights are treated as 0; if the effective sum is
    zero the documented fallback is equal thirds (1/3, 1/3, 1/3). Raw values
    are preserved separately (see verification/_meta provenance).
    """
    cleaned = [w if (isinstance(w, (int, float)) and math.isfinite(w) and w > 0) else 0.0
               for w in (w_resolver, w_similarity, w_annotation)]
    total = sum(cleaned)
    if total <= 0.0:
        return (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
    return (cleaned[0] / total, cleaned[1] / total, cleaned[2] / total)


def build_confidence_meta(cfg) -> dict:
    """v3.142 (Phase 3): confidence composition provenance dict for
    verification/_meta — raw user weights, sum-normalized effective weights,
    formula version and belief/annotation-live constants. Shared by
    VerificationManager.verify_all (monolithic/tests) and the verify_results
    STEP (parallel worker path discards the per-segment temp manager — the
    step must persist meta + class sizes itself).
    """
    weights_raw = (cfg.resolver_weight, cfg.similarity_weight, cfg.annotation_weight)
    w_r, w_s, w_a = normalize_weights(*weights_raw)
    return {
        "confidence_formula_version": CONFIDENCE_FORMULA_VERSION,
        "confidence_formula": "w_r*belief + w_s*match + w_a*annotation",
        "weights_raw": [float(w) if isinstance(w, (int, float)) and math.isfinite(w) else None
                        for w in weights_raw],
        "weights_effective": [w_r, w_s, w_a],
        "belief_constants": {"rho": BELIEF_RHO, "kappa": BELIEF_KAPPA},
        "annotation_live_fetch": cfg.annotation_live_fetch,
        "annotation_live_budget_per_segment": cfg.annotation_live_budget_per_segment,
        "annotation_fetch_timeout_s": cfg.annotation_fetch_timeout_s,
        "annotation_live_min_interval_s": cfg.annotation_live_min_interval_s,
        "min_final_confidence": cfg.min_final_confidence,
    }
from ..signatures.skeletize import from_smiles, hex_to_fp, parse_signature, skeleton_fp as _skel_fp, tanimoto as _skel_tanimoto, fp_to_hex as _fp_to_hex
from ..signatures.tier2fp import tier2_fp as _t2fp, tier2_key as _t2key, tier2_tanimoto as _t2tanimoto
from .models import CHEMICAL_IDENT_TYPES, SKELF_VERIFY_THRESHOLD
from .registry import VerificationRegistry, get_default_registry

# bughunt BH-001: element allowlist for the ELEMENT ground-truth rule —
# the loader classifier's _SINGLE_ATOM_ION_ELEMENTS (channel-vocab metals
# and halides + noble gases), mirrored here so verification cannot be
# talked into ground truth by a rogue signature from a non-ion segment.
from ..loader.metal_scan import ION_CHANNEL_VOCAB as _ION_VOCAB
_ION_ELEMENTS: frozenset[str] = frozenset(
    {s.upper() for s in _ION_VOCAB} | {"HE", "NE", "AR", "KR", "XE", "RN"}
)


def _molecule_skeleton_fp_hex(results, segment: str):
    """Fetch the molecule's skeleton_fp signature hex for a segment, if any."""
    try:
        value = results.get_data(f"signatures/{segment}/generated/skeleton_fp")
    except Exception:
        return None
    if not value:
        return None
    hex_part, _ = parse_signature(str(value))
    return hex_part


def _molecule_smiles(results, segment: str) -> str | None:
    """Fetch the molecule's generated smiles signature for a segment (the
    molecule's OWN structure, used by the D-02 always-compare rule)."""
    try:
        value = results.get_data(f"signatures/{segment}/generated/smiles")
    except Exception:
        return None
    if not value or not isinstance(value, str):
        return None
    return value.split(":", 1)[1] if value.startswith("smiles:") else value


_FORMULA_PARTS_RE = re.compile(r"([A-Z][a-z]?)(\d*)")


def _formula_parts(formula: str) -> dict | None:
    """Parse a plain formula string into element counts (Hill or not)."""
    if not formula or not isinstance(formula, str):
        return None
    parts: dict = {}
    for sym, num in _FORMULA_PARTS_RE.findall(formula.strip()):
        parts[sym] = parts.get(sym, 0) + (int(num) if num else 1)
    return parts or None


def _candidate_formula_parts(canonical_signature) -> dict | None:
    """Formula+H count of a candidate's canonical SMILES via RDKit.
    None when unparseable (never matches, D-16)."""
    if not canonical_signature:
        return None
    try:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors
        mol = Chem.MolFromSmiles(canonical_signature)
        if mol is None:
            return None
        return _formula_parts(rdMolDescriptors.CalcMolFormula(mol))
    except Exception:
        return None


def _water_formula_match(results, segment: str, canonical_signature):
    """v3.143 (D-16): does the candidate stoichiometry match the molecule's
    generated formula? True=match (pin OK), False=mismatch (never pin),
    None=formula unknown (legacy first-skel-1.0 pin behavior).

    The v3.140 pin named the FIRST fingerprint-identical hit "water" — db
    order put hydroxide/hydronium/peroxide in that slot because their
    skeleton fingerprints are identical to water's."""
    try:
        formula = results.get_data(f"signatures/{segment}/generated/molecular_formula")
    except Exception:
        return None
    if not formula:
        return None
    mol_parts = _formula_parts(str(formula))
    if mol_parts is None:
        return None
    cand_parts = _candidate_formula_parts(canonical_signature)
    if cand_parts is None:
        return False
    return cand_parts == mol_parts


def _monoatomic_atom_count(results, segment: str):
    """Atom membership for the segment's molecule fragment, if known.

    Reads universe/segments/<segment>/properties (written by the loader
    facade: atom_count_fragment, fallback atom_count_total). Returns None
    when the properties are unavailable, in which case callers must stay
    on the conservative weighted path.
    """
    try:
        props = results.get_data(f"universe/segments/{segment}/properties") or {}
    except Exception:
        return None
    for key in ("atom_count_fragment", "atom_count_total"):
        value = props.get(key)
        if isinstance(value, int) and value >= 0:
            return value
    return None


def _oxygen_only_water_smiles(results, segment: str) -> str | None:
    """"O" for a water-typed segment without its own structure signatures.

    Crystal-structure waters are deposited as a lone oxygen (no H atoms), so
    no smiles/skeleton_fp is generated and every chemical candidate —
    PubChem CID 962 included — was rejected as fingerprint_unavailable
    (3PTB, live run e1605717: 62 waters "not identified"). The segment is
    water by the loader's typing and its formula signature (H2O, or heavy
    formula O), so water's own structure stands in for the molecule."""
    if _molecule_skeleton_fp_hex(results, segment) or not _water_segment(results, segment):
        return None
    for key, expected in (("molecular_formula", {"H": 2, "O": 1}),
                          ("molecular_formula_heavy", {"O": 1})):
        try:
            formula = results.get_data(f"signatures/{segment}/generated/{key}")
        except Exception:
            formula = None
        if formula and _formula_parts(str(formula)) == expected:
            return "O"
    return None


def _water_segment(results, segment: str) -> bool:
    """True when the analyzed segment is typed water (fragments/segments record
    written by analyze_universe via the loader facade's molecule typing).

    Used by the water ground-truth rule: skeleton fingerprints IDENTICAL to
    the molecule's fp mean exactly one chemical identity (water) regardless of
    which database record supplied the canonical smiles — all skel==1.0 hits
    are the same molecule, one is ground truth, the rest are duplicate records."""

    for key in ("fragments/segments",):
        try:
            segments = results.get_data(key) or []
        except Exception:
            return False
        for entry in segments:
            if isinstance(entry, dict) and entry.get("segment") == segment:
                return entry.get("type") == "water"
    return False


def _element_ground_truth(results, segment: str, ident_type: str, hit_type: str,
                          element: str | None = None) -> bool:
    """True only for the documented element ground-truth rule.

    User ruling 2026-10-11 ("ion identification is by definition ground
    truth — we own it; there is nothing to verify"): for a segment whose
    molecule is a SINGLE atom, an ELEMENT identity hit is the ground truth.
    Annotation-weight corroboration is unprovable by construction for a bare
    element, so the weighted aggregate structurally caps at 80; the override
    lifts final_confidence to 100 (recorded via ground_truth_override).

    Hard scope guards (all must hold, else normal weighted path):
      * ident_type == "ELEMENT" — never a chemical ident type, so the F7
        fingerprint gate and all chemistry verification are untouched;
      * hit_type == "identity" — similarity listings are not assertions;
      * molecule atom membership == 1 — polyatomic single-element fragments
        (S8, carbon clusters) stay on the weighted path;
      * bughunt BH-001: the segment is typed ION by the loader classifier
        and the element is on the single-atom ion allowlist (metals,
        halides, noble gases). A lone C/O/N/P atom from a broken water or
        phosphate is NOT ground truth — it used to verify as "ELEMENT O"
        at 100 for every crystal water in RCSB inputs.
    """
    if ident_type != "ELEMENT" or hit_type != "identity":
        return False
    if _monoatomic_atom_count(results, segment) != 1:
        return False
    if not _ion_segment(results, segment):
        return False
    return element is not None and str(element).upper() in _ION_ELEMENTS


def _ion_segment(results, segment: str) -> bool:
    """True when the analyzed segment is typed ion (fragments/segments
    record written by analyze_universe). BH-001 gate for the ELEMENT
    ground-truth rule."""
    for key in ("fragments/segments",):
        try:
            segments = results.get_data(key) or []
        except Exception:
            return False
        for entry in segments:
            if isinstance(entry, dict) and entry.get("segment") == segment:
                return entry.get("type") == "ion"
    return False


def _structure_rerank_groups(sorted_groups, skel_map, threshold, t2_map=None):
    """Re-order chemical groups within the consensus-sorted candidate list.

    Fixes the structure-blind verify_top_n window cut (audit 2026-09-26:
    formula-family floods are identity-typed at consensus 100, so the top-100
    window excluded the structurally-correct isomer at median rank ~3,097).

    Raise-only semantics: if NO chemical candidate reaches `threshold`
    skeleton similarity, the input ordering is returned UNCHANGED (an
    uninformative/corrupt molecule skeleton cannot alter anything). When the
    threshold is reached by at least one candidate, chemical groups sort by
    (tier-2 sim desc [D-05 pre-rank], tier-1 skeleton sim desc, consensus
    desc); non-chemical groups keep their exact relative positions
    (permutation is confined to chemical slots).

    Red-team batch-4 (D-05): tier-2 leads the chemical order — tier-1
    skeletons are all-equal across a homologue family (DPPC/DMPC both 1.0),
    so only the fine-grained t2 measure ranks the true molecule's record
    first; tier-1 remains the raise-only GATE (threshold untouched).

    Args:
        sorted_groups: list of ((normalized_id, ident_type), metadata) sorted
            by consensus_score descending (legacy order).
        skel_map: {(normalized_id, ident_type): float|None} for chemical
            candidates (None = structure fetch/compute failed; treated as 0).
        threshold: minimum skeleton similarity that activates reranking
            (SKELF_VERIFY_THRESHOLD).
        t2_map: optional {(normalized_id, ident_type): float|None} tier-2
            tanimotos (None values sink below any measured value).

    Returns:
        New list of ((normalized_id, ident_type), metadata) tuples.
    """
    t2_map = t2_map or {}
    best = max(((s or 0.0) for s in skel_map.values()), default=0.0)
    if best < threshold:
        return list(sorted_groups)
    chem = [
        ((key, meta), (skel_map.get(key) or 0.0), (t2_map.get(key)))
        for (key, meta) in sorted_groups
        if key[1] in CHEMICAL_IDENT_TYPES
    ]
    chem.sort(key=lambda item: (-(item[2] if item[2] is not None else -1.0),
                                -item[1],
                                -item[0][1].get("consensus_score", 0.0)))
    chem_iter = iter(chem)
    out = []
    for key, meta in sorted_groups:
        if key[1] in CHEMICAL_IDENT_TYPES:
            out.append(next(chem_iter)[0])
        else:
            out.append((key, meta))
    return out


def _chemical_corroboration(results, segment: str, canonical_signature):
    """Skeleton (tier-1) Tanimoto + tier-2 Tanimoto vs the molecule.

    Tier-1 compares heavy-atom skeletons (protonation-safe GATE). Tier-2
    (D-05) compares the ORIGINAL molecules — molecule's own generated
    smiles vs the candidate canonical smiles — and separates homologues /
    stereoisomers that share one skeleton (DPPC/DMPC t2=0.91, not 1.0).

    Returns (skel_sim, method, t2_sim); Nones where uncomputable.
    """
    if not canonical_signature or not isinstance(canonical_signature, str):
        return None, "fingerprint_unavailable", None
    # oxygen-only crystal water (PDB HOH without H atoms) generates no
    # smiles/skeleton_fp; its molecule is water by type + formula
    water_smiles = _oxygen_only_water_smiles(results, segment)
    # tier-2 first: independent of the skeleton-signature path
    t2_sim = None
    try:
        cand_mol = from_smiles(canonical_signature)
        mol_smiles = _molecule_smiles(results, segment) or water_smiles
        mol_mol = from_smiles(mol_smiles) if mol_smiles else None
        t2_sim = _t2tanimoto(_t2fp(mol_mol), _t2fp(cand_mol))
    except Exception:
        t2_sim = None
    mol_hex = _molecule_skeleton_fp_hex(results, segment)
    if not mol_hex and not water_smiles:
        return None, "fingerprint_unavailable", t2_sim
    try:
        mol_fp = (hex_to_fp(mol_hex) if mol_hex
                  else _skel_fp(from_smiles(water_smiles)))
        cand_fp = _skel_fp(from_smiles(canonical_signature))
        if mol_fp is None or cand_fp is None:
            return None, "fingerprint_unavailable", t2_sim
        return _skel_tanimoto(mol_fp, cand_fp), "skelfp:v1", t2_sim
    except Exception:
        return None, "fingerprint_unavailable", t2_sim


def _database_name(ident_type: str) -> str:
    """v3.143 (D-17): consistent target-database naming derived from the
    ident type. Plain replace("_ID","").lower() yielded 'pubchem_cid' and
    'inchikey' next to 'pdb'/'uniprot' — normalize to the SOURCE database."""
    _MAP = {
        "PUBCHEM_CID": "pubchem", "INCHIKEY": "pubchem",
        "PUBCHEM_FORMULA": "pubchem", "PUBCHEM_STRUCT": "pubchem",
        "CHEMBL_ID": "chembl",
        "SLM_ID": "swisslipids",
    }
    return _MAP.get(ident_type, ident_type.replace("_ID", "").lower())


def _fidelity_order_key(hit):
    """Deterministic tie-break chain for fidelity-first presentation order.

    Contract (UI 2026-10-01): stored order IS display order; backend owns
    ranking, UI owns presentation; the verified flag is never a sort key for
    display purposes (it only defines which hits participate in block 1).

    Red-team batch-4 (D-02): tuple = skeleton bucket (0.05) desc ->
    is-identity desc -> tier-2 tanimoto desc (None = -1.0) -> similarity
    desc (None = -1.0, "unknown") -> belief desc -> evidence count desc ->
    confidence desc -> identifier -> ident_type. The identity slot ranks
    asserted-identity rows (whose S is legitimately absent) above
    similarity-only rows with a measured score, and a missing S no longer
    sinks below a measured degenerate 0.0 in the identity case that produced
    that absence (d_p3 DPPC-vs-DMPC, d_p4 mmCIF-identity-vs-tm:0.0).

    Red-team batch-4 (D-05): tier-2 tanimoto follows identity — within one
    tier-1 skeleton bucket the fine-grained structural match ranks the true
    molecule's exact record above homologues (DPPC 1.0 vs DMPC 0.91) while
    keeping the asserted-identity precedence intact.

    v3.140-1 (observed run b4813beb): similarity_score joins the chain. With
    skel all-equal and confidence plateau-nulled, the prior chain degenerated
    to identifier-ascending — hits carrying real resolver similarity (62.9)
    sorted BELOW sim=None rows purely by CID number accident.
    A6 (2026-10-08): evidence count ranks before confidence within a
    same-skeleton plateau (pubchem-family final_confidence is quantized).
    """
    s = hit.skeleton_sim
    if s is None or (isinstance(s, float) and (math.isnan(s) or math.isinf(s))):
        bucket = -1
    else:
        bucket = round(s / 0.05)
    identity = 1 if getattr(hit, "hit_type", None) == "identity" else 0
    t2 = getattr(hit, "skeleton_t2_sim", None)
    if t2 is None or (isinstance(t2, float) and (math.isnan(t2) or math.isinf(t2))):
        t2 = -1.0
    sim = getattr(hit, "similarity_score", None)
    if sim is None or (isinstance(sim, float) and (math.isnan(sim) or math.isinf(sim))):
        sim = -1.0
    belief = getattr(hit, "belief", None)
    if belief is None or (isinstance(belief, float) and (math.isnan(belief) or math.isinf(belief))):
        belief = -1.0
    ev = getattr(hit, "supporting_evidence_count", 1) or 1
    ident = str(hit.identifier)
    # v3.143 (D-15): compare numerically-typed ids numerically in the
    # tie-break — '10' < '2' under a plain string sort inverted presentation
    # order on every plateau. Numeric ids first, then lexical, both asc.
    ident_key = (0, int(ident), "") if ident.isdigit() else (1, 0, ident)
    return (-bucket, -identity, -t2, -sim, -belief, -ev,
            -(hit.final_confidence or 0.0), ident_key, str(hit.ident_type))


def _fidelity_order_hits(hits):
    """Stable repartition: verified hits first, fidelity-sorted.

    Block 1: all verified hits, sorted by _fidelity_order_key.
    Block 2: everything else, original relative order preserved.

    v3.140-2: eligibility widened from verified chemical ident_types to ALL
    verified hits (observed run b4813beb/seg_3_SOD: the ground-truth ELEMENT
    hit — ident_type ELEMENT, outside CHEMICAL_IDENT_TYPES — stayed in block 2
    beneath 33 rejected chemical candidates even though it was the only true
    answer; for monoatomic segments verified==ELEMENT by construction).
    Ordering-only: no verification state, score, or schema is modified.
    Idempotent: re-application returns the identical order.
    Projection-validated (rerank_projection_v3140.json, 2026-10-21, 5,993
    campaign annotations, cache-only): D-chain validated@5/@10 = 95.9/96.0
    vs baseline 95.8/95.9 (gate 0.7) — at-or-above on every metric.
    """
    block1 = [h for h in hits if h.is_verified]
    if not block1:
        return list(hits)
    block1.sort(key=_fidelity_order_key)
    idx = {id(h) for h in block1}
    block2 = [h for h in hits if id(h) not in idx]
    return block1 + block2


def _ident_family(ident_type: str) -> str:
    """Coarse diversity family for the verify window (red-team batch-4,
    D-03). Each ident type is its own family except three deliberate pools:
    UniProt+SwissProt (same database), the NCBI sequence stores, and all
    chemical identifiers (one chemical window family)."""
    if not ident_type:
        return "other"
    it = ident_type.upper()
    if it in ("UNIPROT_ID", "SWISSPROT_ID"):
        return "uniprot"
    if it in ("NR_ID", "NT_ID", "CORE_NT_ID"):
        return "ncbi"
    if it in CHEMICAL_IDENT_TYPES or it.startswith("CHEBI") or it in (
            "LM_ID", "GLYTOUCAN_ID", "LIPIDMAPS_ID", "SLM_ID"):
        return "chemical"
    _FAMILIES = {
        "PDB_ID": "pdb",
        "ALPHAFOLD_ID": "alphafold",
        "ALPHAFIND_ID": "alphafind",
        "ELEMENT": "other",
    }
    return _FAMILIES.get(it, "other")


def _family_interleave(sorted_groups, top_n: int):
    """Round-robin the consensus-sorted groups across ident families.

    Red-team batch-4 (D-03): one shared window sorted by consensus let a
    single ident type (150 identical lysozyme PDB chains, all consensus 100)
    fill 100/100 slots, evicting the only UniProt-family record entirely.
    Round-robin keeps consensus order WITHIN each family (input order is
    the consensus order) but rotates across families, so every family
    represented in the segment gets window slots before any family's
    flood fills the rest.

    Returns (window, stats) with stats = {"n_groups", "n_window",
    "n_dropped_by_type"} for additive persistence under
    verification/<seg>/window.
    """
    from collections import deque

    families: dict[str, deque] = {}
    order: list[str] = []
    for key, meta in sorted_groups:
        fam = _ident_family(key[1])
        if fam not in families:
            families[fam] = deque()
            order.append(fam)
        families[fam].append((key, meta))

    # D-13b: inside the chemical family, non-formula identity groups
    # (inchikey_*, pubchem_struct identity rows, ...; dedup marks them
    # hit_type "identity") enter the window before candidate and similarity
    # groups.  The consensus-tie lottery (≈14k capped-100 candidates in a
    # formula-flood segment) and the mirror-driven skeleton rerank (which
    # cannot resolve non-CID identifiers such as an InChIKey and buries them
    # below all resolved PubChem candidates) must not evict the exact row:
    # 2026-10-26 campaign evidence — the d13 run dropped the exact
    # inchikey_self @1 answer on all nine 14k-flood segments (2504, 2605,
    # 2623, 2821, 2907, 3098, 5499, 6100, 7564) while ga1 kept it by luck of
    # tie order.
    chem = families.get("chemical")
    if chem:
        exact = deque((k, m) for k, m in chem
                      if (m or {}).get("hit_type") == "identity")
        rest = deque((k, m) for k, m in chem
                     if (m or {}).get("hit_type") != "identity")
        families["chemical"] = exact + rest

    window: list = []
    while len(window) < top_n:
        progressed = False
        for fam in order:
            if len(window) >= top_n:
                break
            if families[fam]:
                window.append(families[fam].popleft())
                progressed = True
        if not progressed:
            break

    stats = {
        "n_groups": len(sorted_groups),
        "n_window": len(window),
        "n_dropped_by_type": {fam: len(q) for fam, q in families.items() if q},
    }
    return window, stats


def _deferred_names(config) -> frozenset:
    if config is None:
        return frozenset()
    from ..identification.registry import deferred_resolver_names
    try:
        return deferred_resolver_names(config)
    except Exception:
        return frozenset()


def _extend_window(window, deduped_all, structure_only, n_extra: int,
                   second_pass=SUPPLEMENTARY_RESOLVERS):
    """Window for a segment with supplementary evidence.

    The regular window keeps its groups and order; each carries the scores
    of ALL its evidence (second-pass sources can only raise them). Then up
    to n_extra groups outside it that second-pass sources (supplementary or
    deferred resolvers) contributed to follow, best
    consensus first, structure-only groups excluded as for the regular
    window. Returns (window, number of appended groups).
    """
    keys = {k for k, _m in window}
    out = [(k, deduped_all.get(k, m)) for k, m in window]
    extra = []
    for key, meta in deduped_all.items():
        if key in keys:
            continue
        sources = {r.split("@", 1)[0] for r in (meta or {}).get("source_resolvers") or []}
        if not sources or not sources & second_pass or sources <= structure_only:
            continue
        extra.append((key, meta))
    extra.sort(key=lambda km: km[1]["consensus_score"], reverse=True)
    extra = extra[:max(0, n_extra)]
    return out + extra, len(extra)


def _compose_confidence(
    w_resolver: float,
    w_similarity: float,
    w_annotation: float,
    resolver_component: float,
    similarity_component: float | None,
    annotation_component: float | None,
) -> float:
    """Weighted confidence composition.

    A None term means UNKNOWN (unmeasured: no worker, fetch/parse failure)
    and must never act as a zero: the formula re-weights over the terms that
    are actually measured (red-team wave-2, item 1c for annotation; corpus c13
    fix F3 for similarity — a UniProt 5xx must not zero the similarity term).
    A real zero score stays a real zero and keeps its weight. Weights are
    pre-normalized (sum == 1), so with all terms measured num/den == num.
    """
    num = w_resolver * resolver_component
    den = w_resolver
    if similarity_component is not None:
        num += w_similarity * similarity_component
        den += w_similarity
    if annotation_component is not None:
        num += w_annotation * annotation_component
        den += w_annotation
    if den <= 0:
        return 0.0
    return num / den


def _persist_ann_scorer_errors(results, errors: dict) -> None:
    """Persist counted annotation-scorer failures additively (red-team
    wave-2 item 1c). In the parallel step path this temp-manager write is
    discarded; the worker returns the dict and the step re-persists it."""
    if errors:
        results.set_data("verification/_meta/annotation_scorer_errors", dict(errors))


class VerificationManager:
    """Manages the verification pipeline for identification results.
    
    Consumes identification results from ResultsManager and re-verifies hits
    by comparing simulation-extracted signatures against canonical database signatures.
    
    Non-verification is a normal outcome, not a fatal failure.
    """
    
    def __init__(
        self, 
        config: RunConfig,
        registry: VerificationRegistry | None = None,
    ) -> None:
        """Initialize the verification manager.
        
        Args:
            config: Run configuration with verification settings.
            registry: VerificationRegistry with workers, fetchers, and scorers.
                     If None, uses get_default_registry() (empty lists).
        """
        self.config = config
        self._verification_config = config.verification
        self._registry = registry if registry is not None else get_default_registry()
    
    def verify_all(
        self,
        results: ResultsManager,
        deadline_epoch: float | None = None,
    ) -> dict[str, list[VerifiedHit]]:
        """Verify all identification hits from the results manager.

        Args:
            results: ResultsManager containing identification results to verify.
            deadline_epoch: Optional wall-clock deadline (time.time() seconds).
                When exceeded, verification returns the partial results gathered
                so far instead of burning more time on fetch-bound candidate
                fan-out (stage-time-budget policy, wave-3 stall fix).

        Returns:
            Dict mapping segment name -> list of VerifiedHit objects.
            Each hit has is_verified=True if verification succeeded, False otherwise.
        """
        import time as _time
        per_segment_results: dict[str, list[VerifiedHit]] = {}
        # Red-team wave-2 (item 1c): counted annotation-scorer failures,
        # persisted additively under verification/_meta at the end.
        _ann_scorer_errors: dict[str, int] = {}

        def _over_budget() -> bool:
            return deadline_epoch is not None and _time.time() > deadline_epoch

        def _remaining_budget_s():
            return (deadline_epoch - _time.time()) if deadline_epoch is not None else None

        # Wall time spent naming PDB hits in this call (display-only, capped).
        _pdb_name_spent = [0.0]

        # Get all segment names from identifiers data
        identifiers_data = results.get_data("identifiers")
        if not identifiers_data or not isinstance(identifiers_data, dict):
            return per_segment_results
        
        segment_names = list(identifiers_data.keys())
        
        # v3.142 (Phase 3): effective composition weights — user raw values
        # normalized by their sum once per run (never per candidate), with
        # provenance written to verification/_meta so any stored row can be
        # traced back to the exact formula + weights that produced it.
        # NOTE: in the parallel step path this temp-manager write is discarded;
        # the step re-persists the identical dict via build_confidence_meta.
        cfg = self._verification_config
        meta = build_confidence_meta(cfg)
        w_resolver, w_similarity, w_annotation = meta["weights_effective"]
        results.set_data("verification/_meta", meta)
        
        for segment in segment_names:
            if _over_budget():
                logger.warning(f"verify_all: deadline exceeded before segment {segment}; returning partial results")
                # v3.143 (red-team D-04): segments cut by the budget are NOT
                # "searched and empty" — mark them partial so consumers can
                # tell a budget cut from a true no-hit.
                for skipped in segment_names[segment_names.index(segment):]:
                    if not results.data_exists(f"identifiers/{skipped}"):
                        continue
                    if results.get_data(f"verification/{skipped}/verified_hits") is None:
                        results.set_data(f"verification/{skipped}/verified_hits", [])
                    results.set_data(f"verification/{skipped}/partial", True)
                return per_segment_results
            # Check if identifiers/{segment}/ exists
            segment_path = f"identifiers/{segment}"
            if not results.data_exists(segment_path):
                continue
            
            # v3.142 (1c): re-arm per-segment live-annotation budget + policy
            cfg = self._verification_config
            begin = getattr(self._registry, "begin_segment", None)
            if callable(begin):
                begin(live_fetch=cfg.annotation_live_fetch,
                      budget=cfg.annotation_live_budget_per_segment,
                      timeout_s=cfg.annotation_fetch_timeout_s,
                      min_interval_s=cfg.annotation_live_min_interval_s)
            
            # Collect and deduplicate hits
            raw_hits = collect_hits(results, segment)
            if not raw_hits:
                continue
            # One compound, one group: InChIKey hits join their PubChem CID.
            raw_hits = merge_inchikey_hits(raw_hits, inchikey_cids_offline)
            
            # D2 (corpus c13): structure evidence scoring mode — "full"
            # (default): structure matches count as corroborating sources;
            # "tiebreak": they are stripped from consensus/belief and may
            # only order equal-consensus sequence-identical rows.
            _struct_mode = getattr(
                getattr(getattr(self, "config", None), "identifiers", None),
                "mmcif_struct_mode", None) or "full"
            # Supplementary databases (identification/supplementary.py): the
            # window is chosen from the regular evidence exactly as before;
            # groups only supplementary sources produced are verified after
            # it. Segments without supplementary hits take the unchanged path.
            # Deferred resolvers (slow databases moved to the second pass)
            # are treated the same way: their evidence never takes a slot
            # the first-pass evidence would have had.
            second_pass = SUPPLEMENTARY_RESOLVERS | _deferred_names(getattr(self, "config", None))
            supp_hits = [h for h in raw_hits
                         if h.resolver_name.split("@", 1)[0] in second_pass]
            deduped_all = None
            if supp_hits:
                deduped_all = deduplicate_and_score(raw_hits, structure_mode=_struct_mode)
                raw_hits = [h for h in raw_hits
                            if h.resolver_name.split("@", 1)[0] not in second_pass]
            deduped = deduplicate_and_score(raw_hits, structure_mode=_struct_mode)
            if not deduped and not deduped_all:
                continue
            
            # Sort groups by consensus_score descending (tiebreak mode: a
            # structure-corroborated group wins score ties — its ONLY
            # allowed scoring effect)
            if _struct_mode == "tiebreak":
                sorted_groups = sorted(
                    deduped.items(),
                    key=lambda x: (x[1]["consensus_score"],
                                   bool(x[1].get("structure_corroborated"))),
                    reverse=True,
                )
            else:
                sorted_groups = sorted(
                    deduped.items(),
                    key=lambda x: x[1]["consensus_score"],
                    reverse=True
                )

            # Take top N
            top_n = self._verification_config.verify_top_n

            # F14: skeleton-aware rerank of chemical candidates so the window
            # stops being a consensus lottery over formula-family floods
            # (gt_absent C1 class, audit 2026-09-26). Raise-only: legacy order
            # is preserved whenever no candidate reaches the gate threshold.
            # D-10: mirror-only resolution (zero network), wall-capped; the
            # measured maps are REUSED by the candidate loop below.
            rerank_skel: dict = {}
            rerank_t2: dict = {}
            rerank_stats = {"n_candidates": 0, "n_resolved": 0,
                            "reason": "error", "wall_s": 0.0}
            try:
                sorted_groups, rerank_skel, rerank_t2, rerank_stats = (
                    self._maybe_structure_rerank(
                        results, segment, sorted_groups, top_n, _over_budget,
                        _remaining_budget_s)
                )
            except Exception as exc:
                logger.warning(
                    f"structure rerank failed for segment {segment} "
                    f"({exc}); keeping consensus order"
                )
            results.set_data(f"verification/{segment}/rerank", rerank_stats)

            # F2b (corpus c13 item 2): structure-only candidate groups (every
            # source resolver a structure-search resolver) must not consume
            # verification-window slots — 2,241 such unverified rows in c13
            # displaced sequence-supported rows (entry 6100's GT fell out of
            # the window). They stay in the candidate record with full
            # attribution; the window simply ignores them.
            _STRUCT_ONLY = frozenset({
                "mmcif_struct", "pdb_struct_protein", "pdb_struct_nucleotide",
                "foldseek_3di", "alphafind_struct", "foldseek_pdb",
            })
            window_groups = [
                (k, m) for k, m in sorted_groups
                if not ({r.split("@", 1)[0]
                         for r in ((m or {}).get("source_resolvers") or [])}
                        and {r.split("@", 1)[0]
                             for r in ((m or {}).get("source_resolvers") or [])}
                        <= _STRUCT_ONLY)
            ]
            n_structure_only_excluded = len(sorted_groups) - len(window_groups)

            top_groups, window_stats = _family_interleave(window_groups, top_n)
            window_stats["n_groups_total"] = len(sorted_groups)
            window_stats["n_structure_only_excluded"] = n_structure_only_excluded
            if deduped_all is not None:
                top_groups, window_stats["n_supplementary"] = _extend_window(
                    top_groups, deduped_all, _STRUCT_ONLY,
                    self._verification_config.verify_top_n_supplementary, second_pass)
            # D-03: persist window composition/truncation additively (legacy
            # runs simply lack the key).
            results.set_data(f"verification/{segment}/window", window_stats)
            
            # Batch-warm canonical structures for chemical candidates (one CSV
            # call per ~50 CIDs instead of N serial 503-prone calls; F7 gate)
            try:
                chem_cids = [str(nid) for (nid, it), _m in top_groups if it in CHEMICAL_IDENT_TYPES]
                if chem_cids:
                    from .fetchers.compound_fetcher import prefetch_pubchem
                    prefetch_pubchem(chem_cids)
            except Exception as warm_exc:
                logger.warning(f"chemical prefetch failed (non-fatal): {warm_exc}")
            
            verified_hits: list[VerifiedHit] = []
            seg_budget_hit = False
            # Water ground-truth rule (v3.140): on water segments, the FIRST
            # fingerprint-identical (skel==1.0) chemical hit is promoted as the
            # water identity; subsequent fingerprint-identical hits are database
            # duplicates of that identity, demoted to unverified with a clear
            # reason instead of 67 near-identical rows (run b4813beb / TIP3).
            water_seg = _water_segment(results, segment)
            water_pinned = False

            for (normalized_id, ident_type), metadata in top_groups:
                if _over_budget():
                    logger.warning(
                        f"verify_all: deadline exceeded mid-segment {segment} "
                        f"({len(verified_hits)}/{len(top_groups)} verified); keeping partial results"
                    )
                    # v3.143 (red-team D-04): keep the gathered hits — the
                    # normal tail below stores them; then flag the segment as
                    # partial and stop (later segments would also be cut).
                    seg_budget_hit = True
                    break
                signature = metadata["signature"]
                signature_type = metadata["signature_type"]
                consensus_score = metadata["consensus_score"]
                source_resolvers = metadata["source_resolvers"]
                hit_type = metadata["hit_type"]
                # D-08: belief counts evidence FAMILIES (dedup). With the
                # F-track flag on, additionally normalize by the number of
                # sources that could report this ident-type class.
                _belief_raw = float(metadata.get(
                    "belief", min(consensus_score, 100.0)))
                if getattr(self._verification_config, "belief_source_normalize", False):
                    group_belief = _normalize_family_belief(
                        metadata.get("n_identity_sources", 0)
                        + metadata.get("n_candidate_sources", 0)
                        + metadata.get("n_similarity_sources", 0),
                        _ident_family(ident_type))
                else:
                    group_belief = _belief_raw
                
                # Look up SignatureFetcher (red-team batch-4: signature-type
                # aware so PDB_ID hits on structure signatures get the
                # structure fetcher, not the sequence one).
                fetcher = self._registry.get_fetcher(ident_type, signature_type=signature_type)
                canonical_signature: str | None = None
                saw_transient = {"v": False}
                if fetcher:
                    try:
                        canonical_signature = fetcher.fetch(normalized_id, ident_type)
                    except TransientFetchError:
                        # transient fetch outage (5xx/timeout): canonical is
                        # UNMEASURED, not absent — flagged below so a dead
                        # UniProt endpoint never reads as "no such sequence".
                        saw_transient["v"] = True
                    except Exception:
                        # Fetch failed, but we continue
                        pass
                
                skeleton_sim = None
                skeleton_method = None
                skeleton_t2 = None
                if ident_type in CHEMICAL_IDENT_TYPES:
                    # D-10: reuse the rerank's mirror-resolved measurements
                    # (never compute the same Tanimoto twice).
                    _rk = (normalized_id, ident_type)
                    if rerank_skel.get(_rk) is not None:
                        skeleton_sim = rerank_skel[_rk]
                        skeleton_method = "skelfp:v1"
                        skeleton_t2 = rerank_t2.get(_rk)
                    else:
                        skeleton_sim, _c_m, skeleton_t2 = _chemical_corroboration(
                            results, segment, canonical_signature
                        )
                        skeleton_method = _c_m if skeleton_sim is not None else None

                # Red-team batch-4 (D-02): verify against EVERY member
                # signature of the group — the representative may be an
                # inchikey/name while another member carries the smiles/
                # fasta with a real worker. The best applicable score wins.
                sig_candidates: list[tuple[str, str | None]] = []
                if signature:
                    sig_candidates.append((signature, signature_type))
                for m_sig, m_type in metadata.get("member_signatures", []):
                    if m_sig and (m_sig, m_type) not in sig_candidates:
                        sig_candidates.append((m_sig, m_type))
                
                # Lazily re-fetch a canonical per distinct signature kind
                # only when the representative's fetch does not apply
                # (structure-vs-sequence routing, 5.1); cached per group.
                _canonical_cache: dict = {signature_type: canonical_signature}

                def _canonical_for(st):
                    if st not in _canonical_cache:
                        f = self._registry.get_fetcher(ident_type, signature_type=st)
                        c = None
                        if f:
                            try:
                                c = f.fetch(normalized_id, ident_type)
                            except TransientFetchError:
                                # transient fetch outage (5xx/timeout): leave
                                # canonical unmeasured, flag for the
                                # similarity_unmeasured rejection label — do
                                # NOT let a 500 pose as "no canonical exists".
                                saw_transient["v"] = True
                            except Exception:
                                pass
                        _canonical_cache[st] = c
                    return _canonical_cache[st]
                
                similarity_score: VerificationScore | None = None
                rejection_reason: str | None = None
                saw_workers = False
                
                for sig_c, st_c in sig_candidates:
                    workers = self._registry.get_applicable_workers(st_c, ident_type)
                    if not workers:
                        continue
                    saw_workers = True
                    canon_c = _canonical_for(st_c)
                    for worker in workers:
                        try:
                            score = worker.verify(
                                sig_c, normalized_id, ident_type,
                                canon_c, signature_type=st_c)
                        except TransientFetchError:
                            saw_transient["v"] = True
                            continue
                        except Exception:
                            # Worker failed, try next one
                            continue
                        if score is not None and (
                                similarity_score is None
                                or score.normalized_score
                                > similarity_score.normalized_score):
                            similarity_score = score
                            break  # first non-None for this signature kind
                
                # D-02 fix b: with a fetched canonical SMILES for a chemical,
                # ALWAYS compare against the molecule's own generated smiles
                # — even when no member signature was worker-applicable —
                # so inchikey/formula/name-represented groups still get a
                # real multi-fingerprint measurement.
                if (ident_type in CHEMICAL_IDENT_TYPES
                        and isinstance(canonical_signature, str)
                        and canonical_signature
                        and similarity_score is None):
                    mol_smiles = _molecule_smiles(results, segment)
                    if mol_smiles:
                        for worker in self._registry.get_applicable_workers(
                                "smiles", ident_type):
                            saw_workers = True
                            try:
                                score = worker.verify(
                                    mol_smiles, normalized_id, ident_type,
                                    canonical_signature,
                                    signature_type="smiles")
                            except Exception:
                                continue
                            if score is not None and (
                                    similarity_score is None
                                    or score.normalized_score
                                    > similarity_score.normalized_score):
                                similarity_score = score
                                break
                
                if similarity_score is None:
                    if saw_transient["v"]:
                        # c13 fix (F3): a transient fetch outage (5xx/timeout)
                        # left the term UNMEASURED — distinct from a measured
                        # failure ("verification_failed"): the blend re-weights
                        # instead of zeroing, and non-identity hits carry this
                        # explicit label.
                        rejection_reason = "similarity_unmeasured"
                    else:
                        rejection_reason = "verification_failed" if saw_workers else "no_worker"
                
                
                # Look up AnnotationQualityScorer (v3.142: honor the
                # enable_annotation_quality config knob — previously unread)
                scorer = (self._registry.get_scorer(ident_type)
                          if cfg.enable_annotation_quality else None)
                annotation_score: float | None = None
                # v3.143 (BACKEND_GAPS G5): display metadata threaded from the
                # scorer's already-fetched payloads onto the hit (None =
                # unavailable; metadata absence never gates verification).
                annotation_name: str | None = None
                annotation_organism: str | None = None
                if scorer:
                    try:
                        # Shared between runs and pods (annotation_cache.py);
                        # only real scores are stored.
                        from . import annotation_cache
                        _live = bool(getattr(cfg, "annotation_live_fetch", True))
                        quality = annotation_cache.get(ident_type, normalized_id, _live)
                        if quality is None:
                            quality = scorer.score(normalized_id, ident_type)
                            annotation_cache.put(ident_type, normalized_id, _live, quality)
                        if quality is not None:
                            annotation_score = quality.normalized_score if hasattr(quality, 'normalized_score') else quality.score
                            annotation_name = getattr(quality, "name", None)
                            annotation_organism = getattr(quality, "organism", None)
                    except Exception as exc:
                        # Red-team wave-2 (item 1c): a scorer failure leaves
                        # the annotation UNKNOWN (None) — never silently
                        # swallowed anymore. Counted per ident_type and
                        # persisted under verification/_meta so a scorer
                        # regression is visible in run telemetry.
                        _ann_scorer_errors[ident_type] = \
                            _ann_scorer_errors.get(ident_type, 0) + 1
                        logger.warning(
                            "annotation scorer failed for %s %s: %s",
                            ident_type, normalized_id, exc,
                        )
                
                # Aggregate final confidence with the run's effective
                # (sum-normalized) weights — computed once in verify_all.
                # v3.142 (R-a): resolver component = calibrated agreement-
                # structure belief (dedup.resolver_belief; chain counts only,
                # never resolver score magnitudes). Fallback to the legacy
                # capped-consensus value only for hand-built legacy metadata
                # dicts that predate the belief field.
                resolver_component = group_belief
                # v3.142 (M-a): similarity component = the verification
                # WORKER's measurement, with skeleton_sim*100 as fallback for
                # chemical rows that never got a worker score. The skeleton
                # fp still gates CHEMICAL verification (SKELF_VERIFY_THRESHOLD)
                # and still leads the fidelity ordering — but it no longer
                # FLOORS the displayed term: raising worker signals (62-64 on
                # skeleton-saturated plateaux) to a constant 100 destroyed the
                # only row-level information exactly at saturated classes.
                # Corpus proof that no ranking changes (5,993 annotations,
                # floor-vs-nofloor identical on all 12 validated@k cells):
                # .tmp/CALIBRATION_v3142.md (checkpoint 0).
                if similarity_score is not None:
                    similarity_component = similarity_score.normalized_score
                elif ident_type in CHEMICAL_IDENT_TYPES and skeleton_sim is not None:
                    similarity_component = skeleton_sim * 100.0
                elif saw_transient["v"]:
                    # c13 fix (F3, reviewer-narrowed): the term is
                    # UNMEASURED only for a transient outage - the blend
                    # re-weights over the measured terms like the annotation
                    # term. A DEFINITIVE failure (404/obsolete accession) or
                    # no_worker keeps the pre-F3 0.0: re-weighting those
                    # would raise identity hits on dead accessions.
                    similarity_component = None
                else:
                    similarity_component = 0.0
                annotation_component = (
                    annotation_score if annotation_score is not None else None
                )

                # Sanitize NaN/Inf in components
                if similarity_component is not None and (math.isnan(similarity_component) or math.isinf(similarity_component)):
                    similarity_component = 0.0
                if annotation_component is not None and (math.isnan(annotation_component) or math.isinf(annotation_component)):
                    annotation_component = 0.0

                # F-07 NOTE: resolver_score magnitudes from pubchem-family
                # resolvers are CONSTANT threshold stubs (ordinal-only within
                # that resolver; see resolvers/pubchem.py docstrings). They
                # never enter the composition: the resolver component is the
                # chain-count belief term (dedup.resolver_belief, v3.142 R-a).
                # The legacy capped-consensus value is still stored on hits as
                # `resolver_score` for traceability of the old field.
                final_confidence = _compose_confidence(
                    w_resolver, w_similarity, w_annotation,
                    resolver_component, similarity_component,
                    annotation_component,
                )
                
                # Sanitize NaN/Inf in final_confidence
                if math.isnan(final_confidence) or math.isinf(final_confidence):
                    final_confidence = 0.0
                
                # Determine if verified
                # Identity hits can be verified without similarity/annotation scores
                # For non-identity hits, require positive evidence (score > 0).
                # Red-team batch-4 (D-09): annotation_score > 0 alone is no
                # longer positive evidence — existence of an annotated record
                # is not a molecule-vs-record comparison.
                min_confidence = self._verification_config.min_final_confidence
                # Red-team batch-4 (known issue #2): a degenerate similarity
                # measurement (0.0-TM, gap-scattered near-zero identity) is
                # not corroboration and can never be positive evidence.
                sim_nondegenerate = (
                    similarity_score is not None
                    and similarity_meets_floor(
                        similarity_score.metric_name,
                        similarity_score.normalized_score)
                )
                if (similarity_score is not None and not sim_nondegenerate
                        and rejection_reason is None):
                    rejection_reason = "below_similarity_floor"
                has_positive_evidence = (
                    sim_nondegenerate or hit_type == "identity"
                )
                
                # F7 chemical gate: identity/candidate hits are NEVER sufficient
                # for chemical compounds - require skeleton-fingerprint
                # corroboration between the molecule and the candidate structure.
                if ident_type in CHEMICAL_IDENT_TYPES:
                    has_positive_evidence = (
                        skeleton_sim is not None
                        and skeleton_sim >= SKELF_VERIFY_THRESHOLD
                    )
                    if not has_positive_evidence:
                        rejection_reason = (
                            "fingerprint_mismatch" if skeleton_sim is not None
                            else "fingerprint_unavailable"
                        )
                    # Water duplicate demotion: fingerprint-identical hits after
                    # the pinned water identity are duplicate db records of it.
                    elif water_seg and skeleton_sim == 1.0 and water_pinned:
                        has_positive_evidence = False
                        rejection_reason = "water_duplicate_identity"
                
                if final_confidence >= min_confidence and has_positive_evidence:
                    # v3.142 Phase 4: visual-collapse class id (see helper
                    # docstring; computed from already-threaded keys only).
                    eq_class_id = _equivalence_class_id(
                        ident_type, normalized_id, signature_type,
                        canonical_signature, similarity_score)
                    # F-17: telemetry flag (ruling 2026-10-04: identity stays
                    # identity either way — flag ONLY records that this
                    # non-chemical identity hit verified with no corroboration
                    # signal at all). No effect on is_verified or any count.
                    verified_without_corroboration = (
                        hit_type == "identity"
                        and ident_type not in CHEMICAL_IDENT_TYPES
                        and similarity_score is None
                    )
                    # Element ground truth (user ruling 2026-10-11): monoatomic
                    # ELEMENT identity hits are ground truth — confidence 100,
                    # rule recorded in ground_truth_override. Everything else
                    # keeps the weighted aggregate unchanged.
                    gt_override = None
                    if _element_ground_truth(results, segment, ident_type,
                                             hit_type, element=normalized_id):
                        final_confidence = 100.0
                        gt_override = "element_monoatomic"
                    # Water ground truth (v3.140): on water segments the first
                    # fingerprint-identical chemical hit IS the water identity;
                    # same confidence lift as element_monoatomic, same rationale
                    # (identity is owned ground truth, corroboration unprovable).
                    elif (water_seg and ident_type in CHEMICAL_IDENT_TYPES
                          and skeleton_sim == 1.0 and not water_pinned
                          and _water_formula_match(results, segment,
                                                   canonical_signature) is not False):
                        final_confidence = 100.0
                        gt_override = "water_triatomic"
                        water_pinned = True
                    # v3.142: confidence is ALWAYS numeric (user ruling: no
                    # "—"/null anywhere). The v3.140 plateau-null block is
                    # removed: with the calibrated belief term (R-a,
                    # never ==100) and the worker-primary similarity term
                    # (M-a, row-varying on plateaux) the former flat-94
                    # family constant cannot form; intra-class sameness is
                    # presented by the equivalence-class collapse instead
                    # (Phase 4), not by hiding the number.
                    emitted_confidence: float | None = min(final_confidence, 100.0)
                    # Create verified hit
                    verified_hit = VerifiedHit(
                        identifier=normalized_id,
                        ident_type=ident_type,
                        database=_database_name(ident_type),
                        resolver_score=min(consensus_score, 100.0),
                        similarity_score=similarity_score.normalized_score if similarity_score else None,
                        annotation_quality_score=annotation_score,
                        final_confidence=emitted_confidence,
                        supporting_evidence_count=len(source_resolvers),
                        is_verified=True,
                        skeleton_sim=skeleton_sim,
                        skeleton_t2_sim=skeleton_t2,
                        skeleton_method=skeleton_method,
                        verified_without_corroboration=verified_without_corroboration,
                        belief=group_belief,
                        equivalence_class_id=eq_class_id,
                        ground_truth_override=gt_override,
                        similarity_details=(similarity_score.details or None
                                            if similarity_score else None),
                        hit_type=hit_type,
                        name=annotation_name,
                        organism=annotation_organism,
                    )
                else:
                    # Create unverified hit (workers may still have run for it)
                    # — same class id when provable, so the collapse semantics
                    # stay complete if a row flips to verified by a rule.
                    eq_class_id = _equivalence_class_id(
                        ident_type, normalized_id, signature_type,
                        canonical_signature, similarity_score)
                    # Create unverified hit
                    if rejection_reason is None:
                        rejection_reason = "below_threshold"
                    
                    verified_hit = VerifiedHit.unverified(
                        identifier=normalized_id,
                        ident_type=ident_type,
                        database=_database_name(ident_type),
                        resolver_score=min(consensus_score, 100.0),
                        supporting_evidence_count=len(source_resolvers),
                        rejection_reason=rejection_reason,
                        # v3.143 (D-17): keep measurements that were actually
                        # taken for this row (worker ran, scorer ran).
                        similarity_score=(similarity_score.normalized_score
                                          if similarity_score else None),
                        annotation_quality_score=annotation_score,
                        similarity_details=(similarity_score.details or None
                                            if similarity_score else None),
                        hit_type=hit_type,
                        skeleton_t2_sim=skeleton_t2,
                    )
                    verified_hit.belief = group_belief
                    verified_hit.equivalence_class_id = eq_class_id
                    if ident_type in CHEMICAL_IDENT_TYPES:
                        verified_hit.skeleton_sim = skeleton_sim
                        verified_hit.skeleton_method = skeleton_method
                
                verified_hits.append(verified_hit)
            
            # F16: fidelity-first presentation order (stored order = display
            # order; ordering-only, deterministic tie-break chain).
            verified_hits = _fidelity_order_hits(verified_hits)
            # 2026-12-01 (g2 UniProt @1 audit): a molecule of several chains
            # ranks its verified hits by the share of the molecule they
            # explain (a single chain's record no longer heads a complex),
            # and hits only derived sources reported rank after primary
            # ones (molecule_coverage.py). Ordering-only and fail-safe: an
            # unmeasured hit keeps its group, a failure keeps the order.
            try:
                from .fetchers.sequence_fetcher import SequenceSignatureFetcher
                from .molecule_coverage import chain_sequences, order_by_molecule
                _sources = {(str(nid), it): set((m or {}).get("source_resolvers") or [])
                            for (nid, it), m in top_groups}
                try:
                    _generated = results.get_data(f"signatures/{segment}/generated") or {}
                except Exception:
                    _generated = {}
                _chains = chain_sequences(_generated if isinstance(_generated, dict) else {})
                _fetcher = SequenceSignatureFetcher()

                def _record_sequences(identifier, ident_type):
                    if ident_type == "PDB_ID":
                        return _fetcher._fetch_pdb_entities(str(identifier))
                    seq = _fetcher.fetch(str(identifier), ident_type)
                    return [seq] if seq else []

                _left = _remaining_budget_s()
                _span = 60.0 if _left is None else max(0.0, min(60.0, (_left - 60.0) * 0.25))
                verified_hits = order_by_molecule(
                    verified_hits, _sources, _chains, _record_sequences,
                    deadline=_time.monotonic() + _span)
            except Exception as exc:
                logger.warning(f"molecule-coverage ordering skipped for {segment}: {exc}")
            # UI pass 2026-11-07/09: PDB hits are named after the matched
            # polymer entity (pdbx_description), not the entry's paper title.
            # Display-only and fail-safe: short uncached requests without
            # retries, a per-segment and a per-run wall budget, and never
            # more than a quarter of what is left of the stage budget above
            # a 60 s reserve, so naming cannot cause a verification budget
            # cut. Any failure keeps the entry title.
            try:
                from .fetchers.sequence_fetcher import SequenceSignatureFetcher
                from .pdb_entity_names import PDB_NAME_BUDGET_S, PDB_NAME_RUN_CAP_S, name_pdb_hits
                remaining = _remaining_budget_s()
                budget = min(PDB_NAME_BUDGET_S, PDB_NAME_RUN_CAP_S - _pdb_name_spent[0])
                if remaining is not None:
                    budget = min(budget, (remaining - 60.0) * 0.25)
                if budget > 0:
                    fetcher = SequenceSignatureFetcher()
                    t_name = _time.monotonic()
                    name_pdb_hits(verified_hits,
                                  lambda pid: fetcher.pdb_entity_records(
                                      pid, timeout=8, tries=1, max_entities=12),
                                  budget_s=budget)
                    _pdb_name_spent[0] += _time.monotonic() - t_name
            except Exception as exc:
                logger.warning("pdb entity naming skipped for %s: %s", segment, exc)
            # Store results back to ResultsManager
            output_path = f"verification/{segment}/verified_hits"
            hits_as_dicts = [dataclasses.asdict(hit) for hit in verified_hits]
            results.set_data(output_path, hits_as_dicts)
            # v3.142 Phase 4 (additive): per-segment class sizes over the
            # verified rows — the UI collapse is visual-only; stored rows and
            # their order/counts are never altered.
            try:
                class_sizes: dict[str, int] = {}
                for h in verified_hits:
                    if h.is_verified and h.equivalence_class_id:
                        class_sizes[h.equivalence_class_id] = (
                            class_sizes.get(h.equivalence_class_id, 0) + 1)
                results.set_data(f"verification/{segment}/class_sizes", class_sizes)
            except Exception:
                pass  # class sizes are presentation-only; never block verify
            
            per_segment_results[segment] = verified_hits
            if seg_budget_hit:
                results.set_data(f"verification/{segment}/partial", True)
                _persist_ann_scorer_errors(results, _ann_scorer_errors)
                return per_segment_results

        _persist_ann_scorer_errors(results, _ann_scorer_errors)
        return per_segment_results

    def _maybe_structure_rerank(self, results, segment, sorted_groups, top_n,
                                _over_budget, _remaining_budget_s=None):
        """Try skeleton-aware rerank of chemical groups before the window cut.

        Returns (groups, skel_map, t2_map, stats):
          - groups: reordered (or unchanged) candidate list
          - skel_map/t2_map: measured values (reused by the main loop so the
            same Tanimoto is never computed twice — D-10)
          - stats: {"n_candidates", "n_resolved", "reason", "wall_s"} for
            additive persistence under verification/<seg>/rerank

        Only acts when the window actually binds: more chemical candidate
        groups than verify_top_n AND the segment has a molecule skeleton_fp.
        Raises no exceptions; falls back to legacy consensus order.

        D-10 (batch-4): candidates resolve through the LOCAL MIRROR ONLY
        (chunked SQL IN — zero network in the rerank; mirror misses keep
        their consensus slot), bounded by verify_rerank_wall_cap_s and
        verify_rerank_budget_fraction of the remaining stage budget. The
        old per-candidate fetcher.fetch fan-out (25k × ≥0.34 s) could eat
        the whole stage budget, after which D-04 emptied the segment.
        """
        stats = {"n_candidates": 0, "n_resolved": 0, "reason": None,
                 "wall_s": 0.0}
        chem_groups = [
            (key, meta) for (key, meta) in sorted_groups
            if key[1] in CHEMICAL_IDENT_TYPES
        ]
        stats["n_candidates"] = len(chem_groups)
        if len(chem_groups) <= top_n:
            stats["reason"] = "window_all_fits"
            return sorted_groups, {}, {}, stats
        mol_hex = _molecule_skeleton_fp_hex(results, segment)
        if not mol_hex:
            stats["reason"] = "no_molecule_skeleton"
            return sorted_groups, {}, {}, stats
        mol_fp = hex_to_fp(mol_hex)
        if mol_fp is None:
            stats["reason"] = "no_molecule_skeleton"
            return sorted_groups, {}, {}, stats
        max_cands = int(
            getattr(self._verification_config, "verify_rerank_max_candidates", 25000)
            or 25000
        )
        if len(chem_groups) > max_cands:
            # GitHub #14: measure the first max_cands in consensus order
            # instead of skipping the whole segment (every phospholipid hit
            # this with 25k-52k pubchem_struct@sim candidates). The unmeasured
            # tail sorts below the measured candidates in consensus order,
            # like a mirror miss.
            logger.info(
                f"structure rerank for segment {segment}: "
                f"{len(chem_groups)} chemical candidates > cap {max_cands}; "
                f"measuring the first {max_cands} in consensus order"
            )
            stats["truncated_from"] = len(chem_groups)
            chem_groups = chem_groups[:max_cands]

        import time as _time
        t0 = _time.time()
        hard_cap = getattr(self._verification_config,
                           "verify_rerank_wall_cap_s", 30.0)
        hard_cap = 30.0 if hard_cap is None else float(hard_cap)
        if _remaining_budget_s is not None:
            rem = _remaining_budget_s()
            frac = getattr(self._verification_config,
                           "verify_rerank_budget_fraction", 0.2)
            frac = 0.2 if frac is None else float(frac)
            cap = min(hard_cap, max(0.0, frac * rem)) if rem is not None else hard_cap
        else:
            cap = hard_cap

        # D-10 part 1: mirror-only bulk CID -> SMILES resolution.
        resolved: dict[str, str] = {}
        cids = [nid for (nid, it), _m in chem_groups if it == "PUBCHEM_CID"]
        if not cids or cap <= 0.0:
            stats["reason"] = ("wall_cap_exceeded" if cids else "no_cid_candidates")
            stats["wall_s"] = round(_time.time() - t0, 3)
            return sorted_groups, {}, {}, stats
        resolved = resolve_cids_offline(cids)

        # D-05: molecule tier-2 fp from its ORIGINAL smiles (fine-grained
        # pre-rank within the tier-1-equal homologue family).
        try:
            _mol_sm = _molecule_smiles(results, segment)
            mol_t2 = _t2fp(from_smiles(_mol_sm)) if _mol_sm else None
        except Exception:
            mol_t2 = None

        skel_map: dict = {}
        t2_map: dict = {}
        capped = False
        for key, meta in chem_groups:
            if _over_budget() or (_time.time() - t0 > cap):
                capped = True
                break
            nid, _it = key
            canonical = resolved.get(nid)
            sim = None
            t2 = None
            if canonical:
                try:
                    cand_mol = from_smiles(canonical)
                    cand_fp = _skel_fp(cand_mol)
                    if cand_fp is not None:
                        sim = _skel_tanimoto(mol_fp, cand_fp)
                    t2 = _t2tanimoto(mol_t2, _t2fp(cand_mol))
                except Exception:
                    sim = None
                    t2 = None
            skel_map[key] = sim
            t2_map[key] = t2

        stats["n_resolved"] = sum(1 for v in skel_map.values() if v is not None)
        stats["wall_s"] = round(_time.time() - t0, 3)
        if capped:
            logger.warning(
                f"structure rerank wall-cap for segment {segment} after "
                f"{len(skel_map)}/{len(chem_groups)} candidates "
                f"({stats['wall_s']}s > cap {cap:.1f}s); keeping consensus order"
            )
            stats["reason"] = "wall_cap_exceeded"
            return sorted_groups, skel_map, t2_map, stats

        if not any((s or 0.0) >= SKELF_VERIFY_THRESHOLD for s in skel_map.values()):
            logger.debug(
                f"structure rerank inert for segment {segment}: "
                f"{len(chem_groups)} chemical candidates, none reached "
                f"{SKELF_VERIFY_THRESHOLD}; consensus order kept"
            )
            stats["reason"] = "below_threshold"
            return sorted_groups, skel_map, t2_map, stats
        out = _structure_rerank_groups(sorted_groups, skel_map, SKELF_VERIFY_THRESHOLD, t2_map)
        best = max((s or 0.0) for s in skel_map.values())
        n_gate = sum(1 for s in skel_map.values() if (s or 0.0) >= SKELF_VERIFY_THRESHOLD)
        stats["reason"] = "ok"
        logger.info(
            f"structure rerank for segment {segment}: {len(chem_groups)} "
            f"chemical candidates ({stats['n_resolved']} mirror-resolved), "
            f"{n_gate} at/above gate {SKELF_VERIFY_THRESHOLD}, best={best:.3f}; "
            f"rerank took {stats['wall_s']}s"
        )
        return out, skel_map, t2_map, stats

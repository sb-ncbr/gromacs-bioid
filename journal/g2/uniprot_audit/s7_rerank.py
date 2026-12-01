"""UniProt @1 audit (2026-11-30): S7 verified-only scoring of a campaign arm
with each segment's verified hits re-ordered by a candidate rule, to see
what a ranking change would do before it is made. Everything else is
campaign_stats.py as the paper runs it (same frame, families, depths).

  RERANK_RULE=base  the stored order (must reproduce the published pass)
  RERANK_RULE=r1    identity asserted only by derived sources (UniRef50
                    cluster representatives, SIFTS PDB->UniProt) is not identity
  RERANK_RULE=r2    multi-chain segment: hits that match the whole segment
                    rank above hits found through one chain's sequence only
  RERANK_RULE=r12   both
  RERANK_RULE=r3    a hit only derived sources found ranks after hits a
                    primary search found
  RERANK_RULE=r123  all three
  RERANK_RULE=cov   multi-chain molecule: rank by the share of the molecule a
                    hit explains (identically matched residues over all of
                    the molecule's residues; 0.05 bins), then as before
  RERANK_RULE=cov3  cov, then r3 (derived-only hits after primary ones)
  RERANK_RULE=covrel3  multi-chain molecule: a hit explaining less than
                    COVREL_TOL of the best-explaining hit's share ranks after
                    the hits that explain a comparable share; within each
                    group r3, then the order as before (no bins: close
                    complexes keep their evidence order)
  RERANK_RULE=all   every rule above from one read of each results file
                    (the NFS read is ~5 h per shard; the rules only re-sort).
                    Writes RERANK_OUT.format(rule=...) + .json/.jsonl/.log.

Runs in the image (/app on sys.path); arguments are campaign_stats.py's.
"""
import contextlib
import os
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, "/app/scripts")
sys.path.insert(0, "/app")
import campaign_stats as cs  # noqa: E402
from src_new.verification.manager import _fidelity_order_key  # noqa: E402

RULE = os.environ.get("RERANK_RULE", "base")
RULES = tuple(os.environ.get("RERANK_RULES", "base,r1,r2,r3,r12,r123,cov,cov3,covrel3").split(","))
COVREL_TOL = float(os.environ.get("COVREL_TOL", "0.9"))
COV_TOP = 30  # hits re-ranked by coverage (S7 reads the top 10)
COV_BIN = 0.05
DERIVED = {"blast_uniref50", "sifts_uniprot"}
FIELDS = ("skeleton_sim", "hit_type", "skeleton_t2_sim", "similarity_score", "belief",
          "supporting_evidence_count", "final_confidence", "identifier", "ident_type")


def _ident(hit) -> str:
    """A stored hit is an id ('P61769', '1A1O_B') or [id, score]; PDB chain
    suffixes are dropped so 1A1O_B counts for the verified entry 1A1O
    (2026-12-01: the first version compared str(hit), so every similarity
    hit and every PDB chain hit was missed and defaulted to whole-segment)."""
    ident = hit[0] if isinstance(hit, (list, tuple)) and hit else hit
    ident = str(ident)
    if len(ident) == 6 and ident[4] == "_" and ident[0].isdigit():
        ident = ident[:4]
    return ident.upper()


def provenance(doc, seg):
    """{identifier: (identity sources, whole-segment?, all sources)}, chain count."""
    block = ((doc.get("data") or {}).get("identifiers") or {}).get(seg) or {}
    out, chains = {}, set()
    for sig, by_res in block.items():
        per_chain = "[" in sig
        if per_chain:
            chains.add(sig.split("[", 1)[1].rstrip("]"))
        if not isinstance(by_res, dict):
            continue
        for res, r in by_res.items():
            if not isinstance(r, dict):
                continue
            for hit in r.get("hits") or []:
                ident = _ident(hit)
                ids, whole, srcs = out.get(ident, (set(), False, set()))
                if r.get("hit_type") == "identity":
                    ids = ids | {res.split("@")[0]}
                out[ident] = (ids, whole or not per_chain, srcs | {res.split("@")[0]})
    return out, len(chains)


def key_for(h, prov, multi):
    ns = SimpleNamespace(**{f: h.get(f) for f in FIELDS})
    if ns.supporting_evidence_count is None:
        ns.supporting_evidence_count = 1
    ids, whole, srcs = prov.get(_ident(h.get("identifier")), (set(), True, set()))
    if RULE in ("r1", "r12", "r123") and ns.hit_type == "identity" and ids and ids <= DERIVED:
        ns.hit_type = "similarity"
    lead = (0 if whole else 1) if (multi and RULE in ("r2", "r12", "r123")) else 0
    derived = 1 if (RULE in ("r3", "r123") and srcs and srcs <= DERIVED) else 0
    return (lead, derived) + tuple(_fidelity_order_key(ns))


_aligner = None
_seq_cache: dict = {}
COV_STATS = {"segments": 0, "scored_hits": 0, "unscored_hits": 0}


def _aligned_identities(record: str, chain: str) -> int:
    """Identically matched residues of a local alignment (the S7 scorer's
    unitary scheme, validation_similarity._align_identity)."""
    global _aligner
    if _aligner is None:
        from Bio.Align import PairwiseAligner
        _aligner = PairwiseAligner()
        _aligner.substitution_matrix = None
        _aligner.match_score, _aligner.mismatch_score = 1.0, 0.0
        _aligner.open_gap_score, _aligner.extend_gap_score = -0.5, -0.1
        _aligner.mode = "local"
    try:
        return int(_aligner.align(record, chain)[0].counts().identities)
    except Exception:  # noqa: BLE001
        return 0


def _record_seqs(ident_type: str, ident: str):
    key = (ident_type, ident)
    if key not in _seq_cache:
        import validation_similarity as vs
        try:
            if ident_type in ("UNIPROT_ID", "SWISSPROT_ID"):
                seq = vs.uniprot_seq(ident)
                _seq_cache[key] = [seq] if seq else None
            elif ident_type == "PDB_ID":
                _seq_cache[key] = vs.pdb_entity_seqs(ident) or None
            else:
                _seq_cache[key] = None
        except Exception:  # noqa: BLE001
            _seq_cache[key] = None
    return _seq_cache[key]


def _chain_seqs(doc, seg) -> dict:
    """{chain: sequence} from the per-chain FASTA signatures."""
    gen = (((doc.get("data") or {}).get("signatures") or {}).get(seg) or {}).get("generated") or {}
    out = {}
    # the sequence-mapped FASTA first; the residue-name one when that is all
    for prefix in ("fasta_map_protein[", "fasta_map_nucleic[", "fasta_resname_protein[", "fasta_resname_nucleic["):
        for k, v in gen.items():
            if k.startswith(prefix) and isinstance(v, str):
                seq = "".join(ln.strip() for ln in v.splitlines() if not ln.startswith(">"))
                if seq:
                    out.setdefault(k.split("[", 1)[1].rstrip("]"), seq)
    return out


def explained_share(h, chains: dict):
    """Identically matched residues over all of the molecule's residues
    (each chain matched by the record's best sequence); None when the
    record's sequence is unknown."""
    seqs = _record_seqs(h.get("ident_type"), str(h.get("identifier")))
    if not seqs:
        return None
    total = sum(len(c) for c in chains.values())
    matched = sum(max(_aligned_identities(r, c) for r in seqs) for c in chains.values())
    return matched / total if total else None


def _relative_coverage_order(hits, doc, seg, prov):
    """covrel3: hits explaining a comparable share of the molecule (at least
    COVREL_TOL of the best) first, the rest after; r3 and the stored order
    within each group. A hit whose share is unknown stays with the first group."""
    chains = _chain_seqs(doc, seg)
    if len(chains) < 2:
        return sorted(hits, key=lambda h: _r3_key(h, prov))
    COV_STATS["segments"] += 1
    head, tail = hits[:COV_TOP], hits[COV_TOP:]
    shares = []
    for h in head:
        share = explained_share(h, chains)
        COV_STATS["scored_hits" if share is not None else "unscored_hits"] += 1
        h["_explained_share"] = share
        shares.append(share)
    best = max((x for x in shares if x is not None), default=None)
    def tier(x):
        return 0 if x is None or best is None or x >= COVREL_TOL * best else 1
    order = sorted(range(len(head)), key=lambda i: (tier(shares[i]), _r3_key(head[i], prov)[0], i))
    return [head[i] for i in order] + tail


def _coverage_order(hits, doc, seg, prov, with_r3: bool):
    chains = _chain_seqs(doc, seg)
    if len(chains) < 2:
        return hits if not with_r3 else sorted(hits, key=lambda h: _r3_key(h, prov))
    COV_STATS["segments"] += 1
    head, tail = hits[:COV_TOP], hits[COV_TOP:]
    scored = []
    for i, h in enumerate(head):
        share = explained_share(h, chains)
        COV_STATS["scored_hits" if share is not None else "unscored_hits"] += 1
        h["_explained_share"] = share
        b = -1.0 if share is None else round(share / COV_BIN) * COV_BIN
        scored.append(((-b, _r3_key(h, prov)[0] if with_r3 else 0, i), h))
    scored.sort(key=lambda x: x[0])
    return [h for _, h in scored] + tail


def _r3_key(h, prov):
    ids, whole, srcs = prov.get(_ident(h.get("identifier")), (set(), True, set()))
    return (1 if srcs and srcs <= DERIVED else 0,)


def verified_hits(doc, rule=None):
    global RULE
    if rule is not None:
        RULE = rule
    out = []
    ver = (doc.get("data") or {}).get("verification") or {}
    for seg_name, seg in ver.items():
        if str(seg_name).startswith("_") or not isinstance(seg, dict):
            continue
        hits = [h for h in seg.get("verified_hits") or [] if isinstance(h, dict) and h.get("is_verified")]
        if RULE in ("cov", "cov3"):
            prov, _ = provenance(doc, seg_name)
            hits = _coverage_order(hits, doc, seg_name, prov, RULE == "cov3")
        elif RULE == "covrel3":
            prov, _ = provenance(doc, seg_name)
            hits = _relative_coverage_order(hits, doc, seg_name, prov)
        elif RULE != "base":
            prov, nch = provenance(doc, seg_name)
            hits.sort(key=lambda h: key_for(h, prov, nch > 1))
        for rank, h in enumerate(hits, 1):
            try:
                conf = float(h.get("final_confidence") or 0.0)
            except Exception:
                conf = 0.0
            out.append((h.get("ident_type"), h.get("identifier"), conf, h.get("skeleton_sim"),
                        h.get("skeleton_method"), h.get("is_verified"), seg_name, rank))
    out.sort(key=lambda x: (x[7], -x[2], str(x[1]), str(x[0])))
    return out


_lock = threading.Lock()
_tls = threading.local()
_cache = {}


def all_rules_hits(doc):
    """Under one lock (RULE is module state): every rule's order of this doc."""
    with _lock:
        _tls.by_rule = {r: verified_hits(doc, r) for r in RULES}
    return _tls.by_rule["base"]


def run_all():
    import argparse
    import json
    import psycopg2
    ap = argparse.ArgumentParser()
    ap.add_argument("--pattern", default="results-g2.json")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--sim-budget", type=int, default=50000)
    args, _ = ap.parse_known_args()
    out = os.environ["RERANK_OUT"]
    sys.path.insert(0, "/app/scripts")
    from validation_similarity import SimEngine
    sim = SimEngine(budget=args.sim_budget)
    print(f"sim engine: {len(sim.pairs)} cached pairs loaded", file=sys.stderr)
    con = psycopg2.connect(cs.DATABASE_URL)
    orig_scan = cs.scan_entry

    def first_scan(eid, root, pattern):
        _tls.by_rule = None
        e, r = orig_scan(eid, root, pattern)
        _cache[eid] = (r, getattr(_tls, "by_rule", None))
        return e, r

    def replay(rule):
        def scan(eid, root, pattern):
            if eid not in _cache:
                first_scan(eid, root, pattern)
            r, by_rule = _cache[eid]
            return eid, (dict(r, hits=by_rule[rule]) if by_rule and "error" not in r else r)
        return scan

    # RERANK_EIDS=<json list>: score only these entries (a targeted audit)
    only = os.environ.get("RERANK_EIDS")
    if only:
        keep = {str(e) for e in json.load(open(only))}
        real_scandir = os.scandir

        class _Entries:
            """os.scandir's iterator, context manager included."""
            def __init__(self, entries):
                self._it = iter(entries)
            def __iter__(self):
                return self
            def __next__(self):
                return next(self._it)
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def close(self):
                pass

        def scandir(path="."):
            with real_scandir(path) as it:
                entries = list(it)
            if os.path.abspath(str(path)) == os.path.abspath(cs.DATA_ROOT):
                entries = [e for e in entries if not e.name.isdigit() or e.name in keep]
            return _Entries(entries)
        cs.os.scandir = scandir
    cs.verified_hits = all_rules_hits
    for i, rule in enumerate(RULES):
        base = out.format(rule=rule)
        cs.scan_entry = first_scan if i == 0 else replay(rule)
        os.environ["S7_DUMP"] = base + ".jsonl"
        with open(base + ".log", "w") as log, contextlib.redirect_stdout(log):
            rep = cs.sql_section(con)
            rep["full"] = cs.full_section(con, cs.DATA_ROOT, 0, args.threads, args.pattern, sim)
            cs.print_report(rep)
            with open(base + ".json", "w") as fh:
                json.dump(rep, fh, indent=2, default=str)
            print(f"\nJSON written to {base}.json")
        print(f"{rule} done", file=sys.stderr)


if __name__ == "__main__":
    assert cs.VERIFIED_ONLY, "run with S7_VERIFIED_ONLY=1"
    if RULE == "all":
        run_all()
    else:
        cs.verified_hits = verified_hits
        sys.argv = ["campaign_stats.py"] + sys.argv[1:]
        cs.main()

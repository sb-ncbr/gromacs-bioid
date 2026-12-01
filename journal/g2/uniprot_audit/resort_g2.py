#!/usr/bin/env python3
"""Re-sort the stored g2 results with the released ranking (2026-12-01).

For every entry: each molecule's verified hits are re-ordered by
src_new.verification.molecule_coverage.order_by_molecule, the production
code (share of a multi-chain molecule a hit explains, then derived-only
sources last, then the stored order), and each measured hit gets its
explained_share. Written to <entry>/results-g2s.json: a full copy when
anything changed, a symlink to results-g2.json otherwise. results-g2.json
itself is never written.

Record sequences come from the S7 scorer's caches (validation_similarity:
local Swiss-Prot / pdbaa+pdbnt first), the same sequences verification
fetches. Runs in the release image (/app on sys.path):
  RESORT_SHARD=k/n python3 resort_g2.py OUT_DIR
OUT_DIR/resort_<k>.jsonl: one line per entry (changed molecules, first hits
before and after).
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/scripts")

from src_new.verification.molecule_coverage import chain_sequences, order_by_molecule  # noqa: E402

ROOT = os.environ.get("VALIDATION_DATA_ROOT", "/data/validation")
SRC, DST = "results-g2.json", "results-g2s.json"


def norm(ident) -> str:
    """A stored search hit is an id ('P61769', '1A1O_B') or [id, score]."""
    ident = ident[0] if isinstance(ident, (list, tuple)) and ident else ident
    ident = str(ident)
    if len(ident) == 6 and ident[4] == "_" and ident[0].isdigit():
        ident = ident[:4]
    return ident.upper()


def sources_by_id(identifiers_block: dict) -> dict:
    out: dict = {}
    for by_res in (identifiers_block or {}).values():
        if not isinstance(by_res, dict):
            continue
        for res, r in by_res.items():
            if isinstance(r, dict):
                for h in r.get("hits") or []:
                    out.setdefault(norm(h), set()).add(res)
    return out


_seqs: dict = {}


def record_sequences(identifier, ident_type):
    key = (ident_type, str(identifier))
    if key not in _seqs:
        import validation_similarity as vs
        try:
            if ident_type == "PDB_ID":
                _seqs[key] = list(vs.pdb_entity_seqs(str(identifier)) or [])
            else:
                s = vs.uniprot_seq(str(identifier))
                _seqs[key] = [s] if s else []
        except Exception:  # noqa: BLE001
            _seqs[key] = []
    return _seqs[key]


def resort(doc) -> list[dict]:
    data = doc.get("data") or {}
    ver = data.get("verification") or {}
    changes = []
    for seg, block in ver.items():
        if str(seg).startswith("_") or not isinstance(block, dict):
            continue
        hits = block.get("verified_hits") or []
        if not hits or not any(isinstance(h, dict) and h.get("is_verified") for h in hits):
            continue
        objs = [SimpleNamespace(**h) for h in hits]
        for o in objs:
            o.explained_share = getattr(o, "explained_share", None)
        by_id = sources_by_id((data.get("identifiers") or {}).get(seg))
        sources = {(o.identifier, o.ident_type): by_id.get(norm(o.identifier), set()) for o in objs}
        gen = (((data.get("signatures") or {}).get(seg) or {}).get("generated")) or {}
        chains = chain_sequences(gen if isinstance(gen, dict) else {})
        new = order_by_molecule(objs, sources, chains, record_sequences)
        before = [h.get("identifier") for h in hits]
        after = [o.identifier for o in new]
        measured = any(o.explained_share is not None for o in new)
        if after != before or measured:
            block["verified_hits"] = [dict(vars(o)) for o in new]
            if after != before:
                changes.append({"segment": seg, "chains": len(chains),
                                "before": before[:3], "after": after[:3]})
    return changes


def main():
    out_dir = sys.argv[1]
    k, n = (int(x) for x in os.environ.get("RESORT_SHARD", "0/1").split("/"))
    os.makedirs(out_dir, exist_ok=True)
    eids = sorted(int(e.name) for e in os.scandir(ROOT)
                  if e.name.isdigit() and os.path.exists(os.path.join(e.path, SRC)))[k::n]
    with open(os.path.join(out_dir, f"resort_{k}.jsonl"), "w") as log:
        for i, eid in enumerate(eids, 1):
            d = os.path.join(ROOT, str(eid))
            src, dst = os.path.join(d, SRC), os.path.join(d, DST)
            with open(src) as fh:
                doc = json.load(fh)
            changes = resort(doc)
            tmp = dst + ".tmp"
            if os.path.lexists(tmp):
                os.unlink(tmp)
            if changes or _has_share(doc):
                with open(tmp, "w") as fh:
                    json.dump(doc, fh)
            else:
                os.symlink(SRC, tmp)
            os.replace(tmp, dst)  # atomic; a previous attempt's file is replaced
            log.write(json.dumps({"eid": eid, "changes": changes}) + "\n")
            if i % 50 == 0:
                print(f"{i}/{len(eids)}", flush=True)
    print("DONE", flush=True)


def _has_share(doc) -> bool:
    for block in ((doc.get("data") or {}).get("verification") or {}).values():
        if isinstance(block, dict) and any(isinstance(h, dict) and h.get("explained_share") is not None
                                           for h in block.get("verified_hits") or []):
            return True
    return False


if __name__ == "__main__":
    main()

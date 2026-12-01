#!/usr/bin/env python3
"""Metal-bond skeleton audit (2026-12-01, user request): would dropping bonds
to metal atoms in the skeleton fingerprint (both the molecule and the
candidate) change which candidates pass verification?

Trigger: heme in run 0de2fd25 (Fe-N bonds guessed from distances) was
rejected against every heme record, whose Fe is a separate ion: skeleton
similarity 0.45; without the Fe-N bonds 0.97-1.0.

For every segment whose molecular formula contains a metal, in the g2
campaign (<root>/<entry>/results-g2.json) and the dm2 runs
(darkmatter/dm2/<slug>/results.json): each chemical candidate in
verification (PubChem CID, InChIKey) gets its SMILES from the local PubChem
mirror, and the skeleton similarity to the molecule (from its stored SMILES)
is computed as today and with metal bonds dropped. A candidate "flips" when
it crosses SKELF_VERIFY_THRESHOLD (0.7) on the skeleton gate; other gates
are not re-run (the stored outcome stands for everything else).

Read-only. Runs in a worker pod (/app on sys.path, the mirror mounted):
  python3 metal_skeleton_audit.py OUT_DIR [--workers 8]
Writes OUT_DIR/segments.jsonl (one line per metal segment) and summary.json.
"""
from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/scripts")

METALS = {
    "Li", "Na", "K", "Rb", "Cs", "Be", "Mg", "Ca", "Sr", "Ba", "Al", "Ga", "In", "Tl", "Sn", "Pb", "Bi",
    "Sc", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn", "Y", "Zr", "Nb", "Mo", "Ru", "Rh", "Pd",
    "Ag", "Cd", "Hf", "Ta", "W", "Re", "Os", "Ir", "Pt", "Au", "Hg", "La", "Ce", "Gd", "Eu", "Tb", "Yb", "U",
}
ELEMENT = re.compile(r"([A-Z][a-z]?)(\d*)")
CHEM_TYPES = {"PUBCHEM_CID", "INCHIKEY"}
ROOT = os.environ.get("VALIDATION_DATA_ROOT", "/data/validation")
THRESHOLD = 0.7


def formula_metals(formula: str) -> set[str]:
    return {el for el, _ in ELEMENT.findall(formula or "") if el in METALS}


MODE = os.environ.get("METAL_MODE", "disconnect")  # "disconnect" (RDKit MetalDisconnector) | "drop" (every metal bond)


def _skel(mol, normalize: bool):
    from rdkit import Chem
    from src_new.signatures.skeletize import skeleton_fp
    if mol is None:
        return None
    if normalize and MODE == "disconnect":
        # the InChI / ChEMBL convention: metal-ligand bonds broken by the
        # standard rules (rdMolStandardize.MetalDisconnector)
        from rdkit.Chem.MolStandardize import rdMolStandardize
        try:
            mol = rdMolStandardize.MetalDisconnector().Disconnect(Chem.Mol(mol))
        except Exception:  # noqa: BLE001
            pass
    elif normalize:
        rw = Chem.RWMol(mol)
        for b in list(rw.GetBonds()):
            if b.GetBeginAtom().GetSymbol() in METALS or b.GetEndAtom().GetSymbol() in METALS:
                rw.RemoveBond(b.GetBeginAtomIdx(), b.GetEndAtomIdx())
        mol = rw.GetMol()
        mol.UpdatePropertyCache(strict=False)
    return skeleton_fp(mol)


def _mol(smiles: str):
    from rdkit import Chem
    if not smiles:
        return None
    m = Chem.MolFromSmiles(smiles)
    if m is None:
        m = Chem.MolFromSmiles(smiles, sanitize=False)
        if m is not None:
            m.UpdatePropertyCache(strict=False)
    return m


def _cand_smiles(ident_type: str, ident: str):
    import validation_similarity as vs
    try:
        if ident_type == "PUBCHEM_CID":
            return vs._cid_smiles(str(ident))
        if ident_type == "INCHIKEY":
            return vs._inchikey_smiles(str(ident))
    except Exception:  # noqa: BLE001
        return None
    return None


def scan(path_and_label):
    path, label = path_and_label
    from src_new.signatures.skeletize import tanimoto
    try:
        with open(path) as fh:
            doc = json.load(fh)
    except Exception:  # noqa: BLE001
        return []
    data = doc.get("data") or {}
    sigs = data.get("signatures") or {}
    ver = data.get("verification") or {}
    out = []
    for seg, s in sigs.items():
        if str(seg).startswith("_") or not isinstance(s, dict):
            continue
        g = s.get("generated") or {}
        metals = formula_metals(g.get("molecular_formula") or "")
        if not metals:
            continue
        hits = [h for h in ((ver.get(seg) or {}).get("verified_hits") or []) if isinstance(h, dict)]
        chem = [h for h in hits if h.get("ident_type") in CHEM_TYPES]
        row = {"run": label, "segment": seg, "formula": g.get("molecular_formula"), "metals": sorted(metals),
               "n_hits": len(hits), "n_chem": len(chem), "verified_before": sum(bool(h.get("is_verified")) for h in hits)}
        mol = _mol(g.get("smiles_not_sanitized") or g.get("smiles") or "")
        if mol is None or not chem:
            row["skipped"] = "no molecule SMILES" if mol is None else "no chemical candidates"
            out.append(row)
            continue
        fp_old, fp_new = _skel(mol, False), _skel(mol, True)
        cands = []
        for h in chem[:60]:
            smi = _cand_smiles(h["ident_type"], h["identifier"])
            cm = _mol(smi) if smi else None
            if cm is None:
                cands.append({"id": h["identifier"], "resolved": False, "verified": bool(h.get("is_verified"))})
                continue
            old = tanimoto(fp_old, _skel(cm, False))
            new = tanimoto(fp_new, _skel(cm, True))
            cands.append({"id": h["identifier"], "type": h["ident_type"], "resolved": True,
                          "verified": bool(h.get("is_verified")), "reason": h.get("rejection_reason"),
                          "stored": h.get("skeleton_sim"), "old": round(old, 3), "new": round(new, 3)})
        res = [c for c in cands if c["resolved"]]
        row["cands"] = cands
        row["agree_old_vs_stored"] = sum(1 for c in res if c["stored"] is not None and abs(c["stored"] - c["old"]) < 0.02)
        row["with_stored"] = sum(1 for c in res if c["stored"] is not None)
        row["gain"] = [c["id"] for c in res if not c["verified"] and c["reason"] == "fingerprint_mismatch"
                       and c["old"] < THRESHOLD <= c["new"]]
        row["loss"] = [c["id"] for c in res if c["verified"] and c["old"] >= THRESHOLD > c["new"]]
        row["verified_after_est"] = row["verified_before"] + len(row["gain"]) - len(row["loss"])
        out.append(row)
    return out


def paths():
    for d in os.scandir(ROOT):
        if d.name.isdigit():
            p = os.path.join(d.path, "results-g2.json")
            if os.path.exists(p):
                yield p, f"g2/{d.name}"
    dm2 = os.path.join(ROOT, "darkmatter", "dm2")
    for d in os.scandir(dm2):
        p = os.path.join(d.path, "results.json")
        if d.is_dir() and not d.name.startswith("_") and os.path.exists(p):
            yield p, f"dm2/{d.name}"


def main():
    out_dir = sys.argv[1]
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 8
    os.makedirs(out_dir, exist_ok=True)
    todo = list(paths())
    rows = []
    with ProcessPoolExecutor(workers) as ex, open(os.path.join(out_dir, "segments.jsonl"), "w") as fh:
        for i, got in enumerate(ex.map(scan, todo, chunksize=8), 1):
            for r in got:
                fh.write(json.dumps(r) + "\n")
                rows.append(r)
            if i % 1000 == 0:
                print(f"{i}/{len(todo)} files, {len(rows)} metal segments", flush=True)
    scored = [r for r in rows if "cands" in r]
    summary = {
        "files": len(todo), "metal_segments": len(rows), "scored": len(scored),
        "skipped": {k: sum(1 for r in rows if r.get("skipped") == k) for k in ("no molecule SMILES", "no chemical candidates")},
        "agreement_old_vs_stored": [sum(r["agree_old_vs_stored"] for r in scored), sum(r["with_stored"] for r in scored)],
        "segments_gaining": sum(1 for r in scored if r["gain"]),
        "segments_unverified_to_verified": sum(1 for r in scored if r["verified_before"] == 0 and r["gain"]),
        "segments_losing": sum(1 for r in scored if r["loss"]),
        "segments_verified_to_unverified": sum(1 for r in scored if r["verified_before"] > 0 and r["verified_after_est"] <= 0),
        "candidates_gained": sum(len(r["gain"]) for r in scored),
        "candidates_lost": sum(len(r["loss"]) for r in scored),
        "by_metal": {},
    }
    for r in scored:
        for m in r["metals"]:
            b = summary["by_metal"].setdefault(m, {"segments": 0, "gaining": 0, "losing": 0})
            b["segments"] += 1
            b["gaining"] += bool(r["gain"])
            b["losing"] += bool(r["loss"])
    with open(os.path.join(out_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()

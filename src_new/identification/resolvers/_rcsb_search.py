"""Shared RCSB Search API POST helper (W3.3 item 1).

One POST to ``https://search.rcsb.org/rcsbsearch/v2/query`` with a single
settle-retry on HTTP *response* errors (4xx/5xx). Production evidence
2026-10-31 (P01): the worker stages the query structure to the shared
adhoc directory (atomic publish), hands the public URL to RCSB, and RCSB's
fetch can race the API pod's NFS negative-lookup cache by a few seconds —
RCSB then reports HTTP 404 for the query while the file is already
published and later fetches return 200. A bounded retry after a short
settle masks that whole race class (and transient RCSB 5xx) without
hiding persistent failures: the second failure stays a countable
``structure_search_unavailable`` error carrying the HTTP status.

Timeouts are NOT retried (the request already waited the full timeout).

c13 S5 (2026-11-04) supersedes the single retry for overload-class
failures: at 120 workers x 2 concurrent runs, mmcif_struct logged HTTP 500
in 345/397 runs of the pdb_struct-on arm (428 failures; c13 at ~80
concurrent runs: 19) and up to 51 timeouts per arm, while the same queries
answered normally at low load and the API pod served all 6,919 query-file
fetches with 200. 5xx, 429, timeouts and connection errors now get up to
three jittered backoff retries (~10/30/60 s); a 404 keeps its single settle
retry; any other 4xx is a deterministic rejection and is not retried.
Concurrent POSTs per worker process are capped (BAT3_RCSB_MAX_CONCURRENT,
default 1), so the fleet's load on RCSB scales with pods, not threads.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time

import requests

from ..base import IdentifierResolutionError

logger = logging.getLogger("identifier")

RCSB_SEARCH_URL = "https://search.rcsb.org/rcsbsearch/v2/query"

# Settle before the single retry: the API pod's NFS negative-lookup cache
# holds a fresh-path 404 for up to tens of seconds; 10 s covered every
# observed race (P01 404 window was seconds, later fetches 200).
RETRY_SETTLE_S = 10.0

# c13 S5: backoff schedule for overload-class failures (5xx/429/timeout/
# connection), jittered x0.75-1.25; and the per-process POST cap.
_BACKOFF_S = (RETRY_SETTLE_S, 30.0, 60.0)
_SLOTS = threading.BoundedSemaphore(
    max(1, int(os.environ.get("BAT3_RCSB_MAX_CONCURRENT", "1") or 1)))


def _malformed_pdb_record(ln: str) -> bool:
    """An ATOM/HETATM line whose fixed columns overflowed: a five-character
    atom name (HD111) spills into altLoc, a five- or six-digit residue
    number (S100000) into iCode and the coordinates."""
    if ln[16:17].isdigit() or ln[26:27].isdigit():
        return True
    try:
        int(ln[22:26])
        float(ln[30:38]), float(ln[38:46]), float(ln[46:54])
    except ValueError:
        return True
    return False


def _clean_pdb_columns(content: bytes) -> bytes:
    """2026-11-30 (dm2 b91 follow-up): RCSB answers HTTP 500 for a query PDB
    whose columns overflowed (zenodo 3604139/7013022/7973838/7974633,
    figshare 21737069: residue numbers past 9999, five-character hydrogen
    names; the same structures with clean columns returned 968 and 2454
    hits). Such a file is rewritten from its whitespace-separated fields:
    residues numbered 1..9999 per chain, hydrogens left out (they carry no
    fold), standard columns. A file without an overflowed record, or one
    whose fields cannot be read back, is returned unchanged."""
    import re
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return content
    atoms = [ln for ln in lines if ln.startswith(("ATOM  ", "HETATM"))]
    if not any(_malformed_pdb_record(ln) for ln in atoms):
        return content
    # 2026-12-01 (b94, dm2 zenodo/3604139): a Martini box wider than 999.999 A
    # fuses the coordinate fields (479.1901002.380), so coordinates are read
    # as three-decimal numbers rather than whitespace-separated fields.
    coord = re.compile(r"-?\d+\.\d{3}")
    records = []
    for ln in atoms:
        t = ln[6:].split()
        try:
            name, resname = t[1], t[2]
            rest = " ".join(t[3:])
            nums = list(coord.finditer(rest))[:3]
            x, y, z = (float(m.group()) for m in nums)
            head = rest[:nums[0].start()].split()
            tail = rest[nums[2].end():].split()
            elem = tail[-1] if tail and re.fullmatch(r"[A-Za-z]{1,2}", tail[-1]) else ""
            if len(head) == 1 and re.fullmatch(r"[A-Za-z]-?\d+", head[0]):
                chain, resseq = head[0][0], head[0][1:]
            elif len(head) == 2:
                chain, resseq = head
            else:
                return content
        except (IndexError, ValueError):
            return content
        if (elem or name[:1]).upper() == "H":
            continue
        records.append((ln[:6].strip(), name, resname, chain, resseq, x, y, z, elem))
    if not records:
        return content
    # coordinates the columns cannot hold side by side are moved to the
    # centroid (structure search does not depend on where the model sits)
    shift = (0.0, 0.0, 0.0)
    if any(abs(v) >= 1000.0 for r in records for v in r[5:8]):
        n = len(records)
        shift = tuple(round(sum(r[5 + i] for r in records) / n, 3) for i in range(3))
    out = ["HEADER    export"]
    number: dict = {}
    last = None
    for serial, (rec, name, resname, chain, resseq, x, y, z, elem) in enumerate(records, 1):
        key = (chain, resseq, resname)
        if key != last:
            number[chain] = number.get(chain, 0) % 9999 + 1
            last = key
        out.append("{:6s}{:5d} {:^4s} {:3s} {:1s}{:4d}    {:8.3f}{:8.3f}{:8.3f}{:6.2f}{:6.2f}          {:>2s}".format(
            rec, serial % 100000, name[:4], resname[:3], chain[:1], number[chain],
            x - shift[0], y - shift[1], z - shift[2], 1.0, 0.0, elem[:2]))
    out.append("END")
    return ("\n".join(out) + "\n").encode("utf-8")


def rcsb_query_content(content: bytes, suffix: str) -> bytes:
    """The structure staged for RCSB structure search: without lone ions and
    virtual-site dummy masses (_without_ions_and_dummies), then, for a PDB
    whose columns still overflow, rewritten cleanly (_clean_pdb_columns).
    A query that needs neither is staged byte-identical."""
    out = _without_ions_and_dummies(content, suffix)
    if suffix.lower().lstrip(".") == "pdb":
        out = _clean_pdb_columns(out)
    return out


def _without_ions_and_dummies(content: bytes, suffix: str) -> bytes:
    """The query structure without single-atom non-polymer residues (ions)
    and virtual-site dummy masses.

    RCSB structure search answers HTTP 500 for any uploaded file holding a
    lone ion atom (probed 2026-11-30 on dm2 osf/9yzjf: the same protein
    without its one Na+ returned 70 hits; Na as ATOM or HETATM, renumbered,
    in its own chain, or a Cl- instead: 500 each). MD segments often carry a
    counter-ion, so the run ended incomplete on every attempt. Ions add
    nothing to a fold search. Residues are runs of consecutive atom records;
    a one-atom residue named like an amino acid or nucleotide (CA-only and
    coarse-grained models) is kept. Unchanged bytes when nothing is dropped
    or when everything would be.

    GROMACS virtual-site dummy masses (pdb2gmx -vsite: MN1/MN2 on NH3+,
    MCB1, MCG1, MCD1 .. on CH3 groups, 7.5-8.5 u) go too: they sit inside
    amino-acid residues, take boron from their mass and RCSB answers 500
    for them as well (g2 entry 2371, 2026-11-30: 496 of them; without them
    the same protein returned 68 hits). No standard polymer atom name
    starts with M."""
    from ...constants import KNOWN_NUCLEIC_ACIDS_CODES, KNOWN_RESIDUE_CODES
    polymer = {k.upper() for k in KNOWN_RESIDUE_CODES} | {k.upper() for k in KNOWN_NUCLEIC_ACIDS_CODES}
    try:
        lines = content.decode("utf-8").splitlines(keepends=True)
    except UnicodeDecodeError:
        return content
    keyed: list = [None] * len(lines)  # (residue key, resname) per atom record
    dummies: set = set()
    if suffix.lower().lstrip(".") == "pdb":
        for i, ln in enumerate(lines):
            if ln.startswith(("ATOM  ", "HETATM")):
                keyed[i] = (ln[17:27], ln[17:20].strip().upper())
                # a 5-character dummy name (MCG11) shifts the residue name by one column
                toks = ln[12:].split()
                if len(toks) > 1 and toks[0].upper().startswith("M") and toks[1].upper() in polymer:
                    dummies.add(i)
    else:
        cols: list = []
        in_loop = False
        for i, ln in enumerate(lines):
            st = ln.strip()
            if st.startswith("_atom_site."):
                if not in_loop:
                    cols, in_loop = [], True
                cols.append(st)
            elif not in_loop or not st:
                continue
            elif st.startswith(("#", "loop_", "_", "data_")):
                in_loop = False
            else:
                parts = st.split()
                if len(parts) != len(cols):
                    return content  # quoted values: leave the file as it is
                row = dict(zip(cols, parts))
                comp = row.get("_atom_site.label_comp_id") or row.get("_atom_site.auth_comp_id") or ""
                key = tuple(row.get(f"_atom_site.{c}") for c in (
                    "label_comp_id", "label_asym_id", "auth_asym_id", "label_seq_id",
                    "auth_seq_id", "pdbx_PDB_ins_code", "pdbx_PDB_model_num"))
                keyed[i] = (key, comp.upper())
                atom = row.get("_atom_site.label_atom_id") or row.get("_atom_site.auth_atom_id") or ""
                if atom.strip('"').upper().startswith("M") and comp.upper() in polymer:
                    dummies.add(i)
    drop = set(dummies)
    i, n = 0, len(lines)
    while i < n:
        if keyed[i] is None:
            i += 1
            continue
        j = i
        while j + 1 < n and keyed[j + 1] is not None and keyed[j + 1][0] == keyed[i][0]:
            j += 1
        if j == i and keyed[i][1] not in polymer:
            drop.add(i)
        i = j + 1
    atoms = sum(1 for k in keyed if k is not None)
    if not drop or len(drop) == atoms:
        return content
    return "".join(ln for k, ln in enumerate(lines) if k not in drop).encode("utf-8")


def _post_once(request: dict, timeout_s: float) -> dict:
    response = requests.post(
        RCSB_SEARCH_URL,
        json=request,
        headers={"Content-Type": "application/json"},
        timeout=timeout_s,
    )
    response.raise_for_status()
    # c13 structure search (S2): RCSB answers a valid query with no matches
    # as HTTP 204 and an empty body. response.json() raised on it, so every
    # legitimate empty result burned the 10 s settle-retry and was counted
    # as structure_search_unavailable.
    if response.status_code == 204:
        return {"total_count": 0, "result_set": []}
    return response.json()


def _unavailable(exc: requests.exceptions.RequestException) -> IdentifierResolutionError:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    detail = f"HTTP {status}" if status is not None else str(exc)
    # 2026-11-21 (mdval audit item 6): RCSB says why it rejects a query in
    # the body ("We could not process your search request"); it was dropped
    if isinstance(status, int) and 400 <= status < 500:
        try:
            body = " ".join(str(response.text or "")[:300].split())
        except Exception:
            body = ""
        logger.warning("RCSB structure search rejected the query (HTTP %s): %s",
                       status, body or "(empty body)")
    return IdentifierResolutionError(f"structure_search_unavailable: {detail}")


def _retries_for(exc: requests.exceptions.RequestException) -> int:
    """How many retries a failure class earns (c13 S5)."""
    if isinstance(exc, requests.exceptions.Timeout):
        return len(_BACKOFF_S)
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is None:  # connection-level (DNS/reset)
        return len(_BACKOFF_S)
    if status == 404:  # P01 adhoc publish race: one settle retry
        return 1
    if status == 429 or status >= 500:
        return len(_BACKOFF_S)
    return 0  # other 4xx: deterministic rejection


def post_rcsb_query(request: dict, *, timeout_s: float = 30.0) -> dict:
    """POST a structure-search query to RCSB with class-dependent retries.

    Args:
        request: RCSB Search API v2 request body.
        timeout_s: Per-attempt timeout.

    Returns:
        Parsed JSON response.

    Raises:
        IdentifierResolutionError: (structure_search_unavailable) when the
            failure persists through the retries its class earns.
    """
    attempt = 0
    while True:
        try:
            with _SLOTS:
                return _post_once(request, timeout_s)
        except requests.exceptions.RequestException as exc:
            allowed = _retries_for(exc)
            if attempt >= allowed:
                if isinstance(exc, requests.exceptions.Timeout):
                    raise IdentifierResolutionError(
                        "structure_search_unavailable: RCSB API request timed out")
                raise _unavailable(exc)
            status = getattr(getattr(exc, "response", None), "status_code", None)
            delay = _BACKOFF_S[attempt] * random.uniform(0.75, 1.25)
            logger.info("RCSB POST failed (%s); retry %d/%d after %.1fs",
                        f"HTTP {status}" if status is not None else exc,
                        attempt + 1, allowed, delay)
            attempt += 1
            time.sleep(delay)


# g1 (2026-11-05): RCSB structure search cannot process large query
# assemblies. Live probe on a 4-chain MDposit system (45,652 atoms, 2,872
# residues): the whole file -> HTTP 400 "We could not process your search
# request" (or a 20 s gateway timeout, HTTP 500, which then burned three
# backoff retries); the same file with correct chain labels -> still 400;
# any single chain (~718 residues) -> 200 with the right family on top.
# Oversized queries are therefore split into per-chain queries (distinct
# chain sequences only, largest first) whose hit lists are merged.
# The limit is on ATOMS, and all-atom MD payloads carry hydrogens (b24 redo,
# entry 2336: one deduplicated 1,133-residue spike chain, 17,472 atoms ->
# still 400; the same chain heavy-atom only, 8,841 atoms -> 200, 663 hits,
# 7TLB/5X5B/7CN8 on top; a 718-residue chain with H, 11,413 atoms -> 200).
# An oversized query therefore drops its hydrogens first and is split only
# when the heavy-atom payload is still too large.
MAX_QUERY_RESIDUES = 1500
MAX_QUERY_ATOMS = 12000
MAX_CHAIN_QUERIES = 4
_MIN_CHAIN_RESIDUES = 20
_CHAIN_LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def _pdb_xyz(line: str) -> tuple[float, float, float]:
    return float(line[30:38]), float(line[38:46]), float(line[46:54])


def _is_hydrogen(line: str) -> bool:
    element = line[76:78].strip().upper()
    if element:
        return element in ("H", "D")
    return line[12:16].strip().upper().lstrip("0123456789").startswith(("H", "D"))


def _n_residues(atoms: list[str]) -> int:
    # residue = run of consecutive records sharing chain/number/name (label
    # and numbering can both repeat across collapsed chains)
    return sum(1 for i, ln in enumerate(atoms)
               if i == 0 or ln[17:27] != atoms[i - 1][17:27])


# 2026-11-21 (mdval audit item 6): chain breaks in input without peptide
# backbone atoms. A CA-only payload (MDR00106551: 2,272 residues, one label)
# had no N/C atoms, so no break was found and the whole oversized text was
# sent (HTTP 400). Consecutive CA atoms of one chain are 3.8 A apart and
# consecutive phosphates up to ~7 A; farther means a new chain.
QUERY_TOO_LARGE = "query_too_large"
_PEPTIDE_BREAK_A = 2.0     # C(i)-N(i+1)
_NA_LINK_BREAK_A = 2.0     # O3'(i)-P(i+1)
_CA_BREAK_A = 4.2          # CA(i)-CA(i+1)
_P_BREAK_A = 8.0           # P(i)-P(i+1)


def _residues(atoms: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    for i, ln in enumerate(atoms):
        if i == 0 or ln[17:27] != atoms[i - 1][17:27]:
            out.append([])
        out[-1].append(ln)
    return out


def _chain_break(prev: dict, cur: dict) -> bool:
    """Whether residue cur does not continue the chain of residue prev
    (atom name -> xyz), judged by the first link both residues carry."""
    import math

    for a, b, limit in (("C", "N", _PEPTIDE_BREAK_A), ("O3'", "P", _NA_LINK_BREAK_A),
                        ("CA", "CA", _CA_BREAK_A), ("P", "P", _P_BREAK_A)):
        if a in prev and b in cur:
            return math.dist(prev[a], cur[b]) > limit
    return False


def _too_large(lines: list[str], max_residues: int, max_atoms: int) -> bool:
    return _n_residues(lines) > max_residues or len(lines) > max_atoms


def split_oversized_query(pdb_text: str,
                          max_residues: int = MAX_QUERY_RESIDUES,
                          max_chains: int = MAX_CHAIN_QUERIES,
                          max_atoms: int = MAX_QUERY_ATOMS) -> list[str]:
    """[pdb_text] when the query is small enough; else the heavy-atom query
    when that fits; else per-chain heavy-atom PDB texts.

    Chains come from the chain column; when the payload carries a single
    label (MDposit topology-less systems collapse every chain to 'A'),
    chains are re-derived at broken links between consecutive residues:
    C(i)-N(i+1) > 2 A, O3'(i)-P(i+1) > 2 A, or, without those atoms
    (CA-only / P-only input), CA-CA > 4.2 A or P-P > 8 A.
    Only ATOM records are kept (CONECT serials would dangle); identical
    chain sequences are queried once. Chains still above the limits are
    not sent (2026-11-21, mdval audit item 6): [] when nothing fits, which
    the resolvers record as not applicable (QUERY_TOO_LARGE).

    2026-12-01 (b94): a query whose columns overflowed is rewritten first
    (_clean_pdb_columns); the fixed-column reads below crashed on it
    ("could not convert string to float: '0  27.50'")."""
    pdb_text = _clean_pdb_columns(pdb_text.encode("utf-8")).decode("utf-8")
    atoms = [ln for ln in pdb_text.splitlines() if ln.startswith("ATOM")]
    n_res = _n_residues(atoms)
    if n_res <= max_residues and len(atoms) <= max_atoms:
        return [pdb_text]
    atoms = [ln for ln in atoms if not _is_hydrogen(ln)]
    if n_res <= max_residues and len(atoms) <= max_atoms:
        return ["\n".join(atoms + ["END"]) + "\n"]

    chains: dict[str, list[str]] = {}
    if len({ln[21] for ln in atoms}) > 1:
        for ln in atoms:
            chains.setdefault(ln[21], []).append(ln)
    else:
        idx, prev = 0, None
        for res in _residues(atoms):
            cur = {ln[12:16].strip(): _pdb_xyz(ln) for ln in res}
            if prev is not None and _chain_break(prev, cur):
                idx += 1
            prev = cur
            label = _CHAIN_LABELS[idx % len(_CHAIN_LABELS)]
            chains.setdefault(f"{idx}", []).extend(ln[:21] + label + ln[22:] for ln in res)

    distinct: dict[tuple, list[str]] = {}
    for lines in chains.values():
        seq = [ln[17:20] for i, ln in enumerate(lines)
               if i == 0 or ln[17:27] != lines[i - 1][17:27]]
        if len(seq) >= _MIN_CHAIN_RESIDUES:
            distinct.setdefault(tuple(seq), lines)
    fitting = [lines for lines in distinct.values()
               if not _too_large(lines, max_residues, max_atoms)]
    if len(fitting) < len(distinct):
        logger.info("RCSB structure query: %d of %d chains above the size limit "
                    "(%d residues / %d atoms) not sent", len(distinct) - len(fitting),
                    len(distinct), max_residues, max_atoms)
    picked = sorted(fitting, key=len, reverse=True)[:max_chains]
    return ["\n".join(lines + ["END"]) + "\n" for lines in picked]


def merge_hit_lists(hit_lists: list[list[tuple[str, float]]]) -> list[tuple[str, float]]:
    """Union of per-chain hit lists, best score per identifier, best first."""
    best: dict[str, float] = {}
    for hits in hit_lists:
        for ident, score in hits:
            if ident not in best or score > best[ident]:
                best[ident] = score
    return sorted(best.items(), key=lambda kv: kv[1], reverse=True)

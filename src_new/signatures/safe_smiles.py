"""RDKit parsing of database SMILES that cannot stall a run (issue 6468).

RDKit 2026.09.2 never finishes sanitizing some large interlocked macrocycles:
the cyclodextrin cages PubChem CID 156616318, 156618755 and 171122857
(27 independent rings, 277-286 heavy atoms) ran for more than 20 minutes and
grew the process by about 33 MB/s, while RDKit 2024.09.5 parses them in
0.01 s. They came up as similarity candidates of gamma-cyclodextrin
(MDposit deposit 6468), and the run was killed for memory in verification.
A call into RDKit cannot be interrupted, so a SMILES with many rings is
first parsed in a child process under a time and memory limit, and dropped
(None, as for an unparseable SMILES) when the child does not finish.
Molecules with fewer rings, almost all of them, are parsed directly as before.
"""
from __future__ import annotations

import logging
import resource
import sys
import threading
from typing import Optional

from rdkit import Chem

from ..cancellation import run_subprocess

logger = logging.getLogger("base")

# Independent rings (bonds - atoms + fragments) from which a SMILES is first
# parsed in a child process; the stalling cages have 27.
RISKY_RINGS = 25
# a child parses an ordinary SMILES, RDKit import included, in about 0.1 s; the
# probe time counts against the verification re-ranking cap (30 s)
PROBE_TIMEOUT_S = 3.0
PROBE_MEM_BYTES = 2 << 30
_PROBE = "import sys\nfrom rdkit import Chem\nChem.MolFromSmiles(sys.stdin.read())\n"
_VERDICT_MAX = 4096

_verdicts: dict[str, bool] = {}
_lock = threading.Lock()


def ring_count(mol: "Chem.Mol") -> int:
    """Independent rings of an unsanitized molecule, without ring perception."""
    return mol.GetNumBonds() - mol.GetNumAtoms() + len(Chem.GetMolFrags(mol))


def _limit_memory() -> None:  # runs in the child before exec
    resource.setrlimit(resource.RLIMIT_AS, (PROBE_MEM_BYTES, PROBE_MEM_BYTES))


def _parses_in_time(smiles: str) -> bool:
    with _lock:
        known = _verdicts.get(smiles)
    if known is not None:
        return known
    try:
        proc = run_subprocess([sys.executable, "-I", "-c", _PROBE], input=smiles,
                              timeout=PROBE_TIMEOUT_S, text=True, preexec_fn=_limit_memory)
        ok = proc.returncode == 0
    except Exception as exc:  # subprocess.TimeoutExpired, OSError
        logger.warning("safe_smiles: probe failed (%s)", type(exc).__name__)
        ok = False
    with _lock:
        if len(_verdicts) >= _VERDICT_MAX:
            _verdicts.clear()
        _verdicts[smiles] = ok
    return ok


def mol_from_smiles(smiles: str) -> Optional["Chem.Mol"]:
    """Chem.MolFromSmiles(smiles), or None when it fails or would not finish."""
    if not smiles:
        return None
    raw = Chem.MolFromSmiles(smiles, sanitize=False)
    if raw is None:
        return None
    if ring_count(raw) >= RISKY_RINGS and not _parses_in_time(smiles):
        logger.warning(
            "safe_smiles: SMILES with %d rings and %d atoms skipped: RDKit did not parse it "
            "within %.0f s / %d GiB", ring_count(raw), raw.GetNumAtoms(), PROBE_TIMEOUT_S,
            PROBE_MEM_BYTES >> 30)
        return None
    return Chem.MolFromSmiles(smiles)

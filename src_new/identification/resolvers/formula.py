"""Molecular formula identifier resolver using PubChem PUG-REST."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


from ...utils.net import prefer_ipv4 as _prefer_ipv4
_prefer_ipv4()

from ..base import IdentifierResolver, IdentifierResolutionError

if TYPE_CHECKING:
    from ...config.loader import RunConfig

logger = logging.getLogger("identifier")

_FORMULA_TOKEN = re.compile(r"([A-Z][a-z]?)(\d*)")


def is_element_formula(signature) -> bool:
    """Element symbols with optional counts, every symbol a real element
    (D/T allowed). A leaked capital atom type (CL, NA, ZN in 'C2NA4') is
    not a formula: PubChem answers it with HTTP 500, which counted as an
    outage and left the run incomplete (g2 entries 2071-2119, 2026-11-29)."""
    from ...constants import ATOMTABLE_ELEMENTS_MASSES
    if not isinstance(signature, str) or not signature:
        return False
    if not re.fullmatch(r"([A-Z][a-z]?\d*)+", signature):
        return False
    return all(sym in ATOMTABLE_ELEMENTS_MASSES or sym in ("D", "T")
               for sym, _ in _FORMULA_TOKEN.findall(signature))


def _create_retry_session(retry_attempts: int = 1, retry_delay: int = 10) -> requests.Session:
    """Create a requests session with retry logic."""
    session = requests.Session()
    retry = Retry(
        total=retry_attempts,
        backoff_factor=retry_delay,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "POST"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


class FormulaResolver(IdentifierResolver):
    """Resolver for molecular formula signatures using PubChem PUG-REST.

    Converts molecular formula to PubChem CID(s) via exact lookup.
    Similarity search is not applicable for formula (exact composition).
    """

    name = "formula_pubchem"
    identifier_type = "PUBCHEM_CID"
    accepted_signatures = ["formula"]

    def __init__(self, config: RunConfig) -> None:
        """Initialize formula resolver.

        Args:
            config: RunConfig instance containing pubchem settings.
        """
        super().__init__(config)
        self._session = _create_retry_session(
            retry_attempts=config.pubchem.retry_attempts,
            retry_delay=config.pubchem.retry_delay_s,
        )

    def _is_applicable(self, signature: str) -> bool:
        """Check if signature looks like a valid molecular formula.

        Args:
            signature: The formula string to check.

        Returns:
            True if signature matches basic formula pattern.
        """
        return is_element_formula(signature)

    def _resolve_identity(self, signature: str, working_directory: str) -> list[str]:
        """Resolve molecular formula to PubChem CID(s) via exact lookup.

        Args:
            signature: Molecular formula string to resolve.
            working_directory: Unused.

        Returns:
            List of CID strings.

        Raises:
            IdentifierResolutionError: If resolution fails.
        """
        return fetch_cids_from_formula(signature, self._session, self.config)

    def _resolve_similarity(self, signature: str, working_directory: str) -> list[tuple[str, float]]:
        """Resolve formula to similar identifiers.

        Not applicable for molecular formula (exact composition). Returns empty list.

        Args:
            signature: Molecular formula string.
            working_directory: Unused.

        Returns:
            Empty list (similarity not applicable for formula).
        """
        # Formula is an exact composition identifier; similarity search not applicable
        return []


class FormulaChEMBLResolver(IdentifierResolver):
    """Molecular formula -> ChEMBL IDs via the ChEMBL EBI REST API.

    Offline-PUG fallback for FormulaResolver: PubChem fastformula has been
    cluster-blocked (503) since 2026-09-12. ChEMBL's molecule index supports
    exact full-molecular-formula filtering and stays reachable (200-OK), and
    the verification fetch chain is ChEMBL-native. System-scale formulas
    (whole-segment protein water shells) simply 0-hit - cheap pass.
    """

    name = "formula_chembl"
    identifier_type = "CHEMBL_ID"
    accepted_signatures = ["formula"]

    def __init__(self, config: RunConfig) -> None:
        """Initialize with retry session (pubchem retry settings reused).

        OQ-11 (2026-10-05): local mirror first when present
        (chembl.local_db_path, EBI sqlite-derived) — the EBI REST formula
        channel is dead upstream (payloads carry no formula fields; coded
        filter HTTP-400-swallowed), so the REST session below remains only
        as a degrading fallback, with one construction-time warning when
        the mirror is absent.
        """
        super().__init__(config)
        self._session = _create_retry_session(
            retry_attempts=config.pubchem.retry_attempts,
            retry_delay=config.pubchem.retry_delay_s,
        )
        from ...molecules.chembl_db import ChEMBLDB

        local_path = getattr(config.chembl, "local_db_path", "")
        self._db = ChEMBLDB(local_path) if local_path else None
        if self._db is None or not self._db.exists():
            logger.warning(
                "formula_chembl mirror DB missing at %r; falling back to EBI REST "
                "(upstream formula support is dead — expect soft-fail empty hits)",
                local_path,
            )

    def _is_applicable(self, signature: str) -> bool:
        """Element symbols followed by optional numbers."""
        return is_element_formula(signature)

    def _resolve_identity(self, signature: str, working_directory: str) -> list[str]:
        """Resolve molecular formula to ChEMBL IDs via exact lookup.

        OQ-11: local ChEMBL mirror when present (offline, deterministic);
        otherwise the legacy EBI REST path.
        """
        if self._db is not None and self._db.exists():
            try:
                return self._db.by_formula(signature.strip())
            except Exception as exc:
                raise IdentifierResolutionError(
                    f"[Identifier] Local ChEMBL mirror formula lookup failed: {exc}"
                ) from exc
        return fetch_chembl_ids_from_formula(signature.strip(), self._session)

    def _resolve_similarity(self, signature: str, working_directory: str) -> list[tuple[str, float]]:
        """Not applicable for molecular formula (exact composition)."""
        return []


def fetch_chembl_ids_from_formula(
    formula: str,
    session: requests.Session,
    limit: int = 200,
) -> list[str]:
    """Fetch ChEMBL IDs for a molecular formula via the EBI REST API.

    Soft-fails like the PUG variant: 400/404 (bad/absent formula) -> []; other
    transport errors raise IdentifierResolutionError so attempts are logged.
    """
    url = "https://www.ebi.ac.uk/chembl/api/data/molecule.json"
    params = {"molecule_structures__full_molformula__exact": formula, "limit": str(limit)}
    try:
        response = session.get(url, params=params, timeout=30)
        response.raise_for_status()
        data = response.json()
        out: list[str] = []
        seen: set[str] = set()
        for m in data.get("molecules", []) or []:
            cid = (m.get("molecule_chembl_id") or "").strip()
            if cid and cid not in seen:
                seen.add(cid)
                out.append(cid)
        return out
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code in (400, 404):
            return []
        raise IdentifierResolutionError(f"[Identifier] ChEMBL formula lookup failed: {exc}")
    except Exception as exc:
        raise IdentifierResolutionError(f"[Identifier] ChEMBL formula lookup failed: {exc}")


def fetch_cids_from_formula(
    formula: str,
    session: requests.Session,
    config: RunConfig,
) -> list[str]:
    """Fetch PubChem CIDs for a molecular formula via PUG-REST.

    Args:
        formula: Molecular formula string.
        session: Requests session with retry logic.
        config: RunConfig for retry settings.

    Returns:
        List of CID strings.

    Raises:
        IdentifierResolutionError: If request fails.
    """
    # Use fastformula endpoint for faster lookup
    url = f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/fastformula/{formula}/cids/txt"

    try:
        response = session.get(url, timeout=30)
        response.raise_for_status()
        cids_text = response.text.strip()

        if not cids_text or "status" in cids_text.lower():
            return []

        return [cid.strip() for cid in cids_text.split("\n") if cid.strip().isnumeric()]
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 404:
            # Formula not found - return empty, not an error
            return []
        raise IdentifierResolutionError(f"[Identifier] PubChem formula lookup failed: {exc}")
    except Exception as exc:
        raise IdentifierResolutionError(f"[Identifier] PubChem formula lookup failed: {exc}")

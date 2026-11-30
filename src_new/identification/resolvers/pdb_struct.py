"""PDB structure identifier resolver using RCSB Search API."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile


from ...config.loader import RunConfig
from ..base import IdentifierResolver, IdentifierResolutionError, safe_tmp_dir
from ._rcsb_search import (QUERY_TOO_LARGE, merge_hit_lists, post_rcsb_query,
                           split_oversized_query)
from ._ssh_upload import has_ssh_config, ssh_delete, ssh_upload
from .mmcif import _AMINO_RESNAMES, _NA_RESNAMES
from ...constants import FORCE_FIELD_RESIDUE_PARENTS
from ...molecules.nucleic_acid import normalize_nucleic_resname

logger = logging.getLogger("identifier")


def _na_only_pdb_payload(text: str) -> bool:
    """2026-11-21 (mdval audit item 2): True when the PDB text has nucleic-acid
    residues and no amino-acid residue (residue name, columns 18-21). The
    RCSB structure search has no pure nucleic-acid mode (F-23: 1BNA payload
    -> HTTP 400). Text with neither stays False (the server decides)."""
    na = False
    for line in text.splitlines():
        if not line.startswith(("ATOM", "HETATM")):
            continue
        rn = line[17:21].strip().upper()
        rn = FORCE_FIELD_RESIDUE_PARENTS.get(rn, rn)
        if rn in _AMINO_RESNAMES:
            return False
        if rn in _NA_RESNAMES or normalize_nucleic_resname(rn) is not None:
            na = True
    return na


class PDBStructResolver(IdentifierResolver):
    """
    PDBStructResolver identifies protein/nucleic acid structures using PDB structure database search.
    """

    def __init__(self, config: RunConfig, as_protein: bool, as_nucleotide: bool) -> None:
        """
        Initialize PDBStructResolver.
        
        Args:
            config: RunConfig instance.
            as_protein: True for protein mode.
            as_nucleotide: True for nucleotide mode.
        """
        super().__init__(config)
        assert as_protein or as_nucleotide, "One mode of operation is necessary"
        
        self._protein_mode = as_protein
        self._nucleotide_mode = as_nucleotide
        
        # Set resolver metadata
        self.name = "pdb_struct_protein" if as_protein else "pdb_struct_nucleotide"
        self.identifier_type = "PDB_ID"
        # 2026-11-21 (mdval audit item 2): topology_less_pdb (any polymer
        # segment) goes to the protein search only: the nucleotide mode
        # declined it for every protein segment (the na_mode_unsupported
        # note of 96% of g1 runs, read as "nucleic acid not searched"); the
        # protein mode declines pure nucleic-acid payloads itself
        # (_resolve_similarity).
        self.accepted_signatures = (["pdb_protein", "topology_less_pdb"] if as_protein
                                    else ["pdb_nucleic"])
        
        self.config = config

    def _is_applicable(self, signature: str) -> bool:
        """
        Check if signature is applicable (assumes PDB output is valid).
        
        Args:
            signature: The signature string to check.
            
        Returns:
            True (always applicable for valid PDB signatures).
        """
        return True

    def _resolve_identity(self, signature: str, working_directory: str) -> list[str]:
        """
        Resolve signature to exact-match identifiers.
        
        Args:
            signature: PDB structure string.
            working_directory: Working directory for operations.
            
        Returns:
            List of PDB identifiers with >= 99.9% similarity.
        """
        # Create temp file for PDB structure
        fd, pdb_path = tempfile.mkstemp(suffix=".pdb", dir=safe_tmp_dir(working_directory))
        os.close(fd)
        
        try:
            with open(pdb_path, 'w') as f:
                f.write(signature)
            
            deployment_file_access = self.config.pdb.use_deployment_file_access
            
            results = self._pdb_fetch_identical_structures(pdb_path, deployment_file_access)
            return results
        except Exception as exc:
            logger.warning(f"PDB structure resolution failed: {exc}")
            # GitHub #39: a failed search is an error, not zero hits (a
            # per-chain split keeps the other chains' hits, uncached)
            self._last_error = f"structure_search_failed: {exc}"
            self._uncacheable = True
            return []
        finally:
            if os.path.exists(pdb_path):
                os.unlink(pdb_path)

    def _resolve_similarity(self, signature: str, working_directory: str) -> list[tuple[str, float]]:
        """
        Resolve signature to similar identifiers.
        
        Args:
            signature: PDB structure string.
            working_directory: Working directory for operations.
            
        Returns:
            List of (identifier, similarity_score) tuples.
        """
        # F-23 containment (2026-10-04): in nucleotide mode the uploaded
        # payload is pure nucleic acid, which the protein-centric RCSB
        # structure-search backend rejects by design — HTTP 400 (proven live:
        # 1UBQ payload -> 200/464; 1BNA payload -> 400). Pre-F-23 every NA
        # entry burned an attempt and produced fake-fixable 400 spam in
        # stage_errors. Skip the call and record the declared verdict
        # `na_mode_unsupported` instead (countable, non-failure class).
        if getattr(self, "_nucleotide_mode", False):
            logger.info(
                "RCSB structure search skipped (pdb_struct): nucleotide-mode "
                "payload is rejected by design upstream; verdict=na_mode_unsupported"
            )
            self._last_error = "na_mode_unsupported"
            return []
        # 2026-11-21 (mdval audit item 2): the same for a pure nucleic-acid
        # topology_less_pdb payload reaching the protein mode.
        if _na_only_pdb_payload(signature):
            logger.info(
                "RCSB structure search skipped (pdb_struct): pure nucleic-acid "
                "payload is rejected by design upstream; verdict=na_mode_unsupported"
            )
            self._last_error = "na_mode_unsupported"
            return []

        # g1: RCSB rejects large query assemblies; split them per chain
        queries = split_oversized_query(signature)
        if not queries:
            # 2026-11-21 (mdval audit item 6): no chain fits RCSB's limits
            logger.info("RCSB structure search skipped (pdb_struct): every chain "
                        f"above the size limit; verdict={QUERY_TOO_LARGE}")
            self._last_error = QUERY_TOO_LARGE
            return []
        if len(queries) > 1:
            logger.info(f"RCSB structure query oversized; split into "
                        f"{len(queries)} per-chain queries")
        return merge_hit_lists([self._similarity_one(q, working_directory)
                                for q in queries])

    def _similarity_one(self, signature: str, working_directory: str) -> list[tuple[str, float]]:
        """One RCSB similarity search for a PDB query text."""
        # Create temp file for PDB structure
        fd, pdb_path = tempfile.mkstemp(suffix=".pdb", dir=safe_tmp_dir(working_directory))
        os.close(fd)
        
        try:
            with open(pdb_path, 'w') as f:
                f.write(signature)
            
            deployment_file_access = self.config.pdb.use_deployment_file_access
            
            results = self._pdb_fetch_similar_structures(pdb_path, deployment_file_access)
            return results
        except Exception as exc:
            logger.warning(f"PDB structure resolution failed: {exc}")
            # GitHub #39: a failed search is an error, not zero hits (a
            # per-chain split keeps the other chains' hits, uncached)
            self._last_error = f"structure_search_failed: {exc}"
            self._uncacheable = True
            return []
        finally:
            if os.path.exists(pdb_path):
                os.unlink(pdb_path)

    def _upload_file(self, pdb_path: str) -> str | None:
        """
        Upload PDB file to remote server via SSH/SCP.
        
        Args:
            pdb_path: Path to the PDB file.
            
        Returns:
            Public URL to the uploaded file, or None if upload failed.
        """
        config = self.config.pdb
        
        if config.use_deployment_file_access:
            logger.debug("Using deployment file access; no upload needed")
            return None
        
        if not has_ssh_config(config):
            logger.debug("SSH config not present; cannot upload")
            return None
        
        # Use curr_uuid for remote subdir, or generate a temp one
        uuid = config.curr_uuid or "temp"
        remote_subdir = f"{uuid}/input"
        
        public_url = ssh_upload(pdb_path, remote_subdir, config)
        return public_url

    def _stage_adhoc_url(self, pdb_path: str) -> str | None:
        """W3.2 item 3 (A9): write the query PDB to the shared adhoc
        directory as <sha256>.pdb and return its run-independent public
        URL (same fix shape as mmCIF BH-044). Returns None when adhoc
        staging is not configured/possible; the caller then keeps the
        legacy per-run URL path."""
        adhoc_dir = getattr(self.config.pdb, "adhoc_files_dir", "") or \
            os.environ.get("BAT3_ADHOC_DIR", "")
        if not adhoc_dir:
            return None
        try:
            import hashlib
            from pathlib import Path
            root = Path(adhoc_dir)
            root.mkdir(parents=True, exist_ok=True)
            from ._rcsb_search import rcsb_query_content
            content = rcsb_query_content(Path(pdb_path).read_bytes(), ".pdb")
            sha = hashlib.sha256(content).hexdigest()
            target = root / f"{sha}.pdb"
            if not target.exists():
                tmp = root / f".{sha}.tmp"
                tmp.write_bytes(content)
                os.replace(tmp, target)  # atomic publish
            base = self.config.pdb.deployment_file_url.rstrip('/')
            return f"{base}/files/adhoc/{sha}.pdb"
        except Exception as exc:
            logger.warning(f"PDB adhoc staging failed (legacy URL follows): {exc}")
            return None

    def _delete_file(self, pdb_name: str) -> None:
        """
        Remove uploaded PDB file from remote server via SSH.
        
        Args:
            pdb_name: Name of the file to delete (actually the full remote subdir path in upload mode).
        """
        config = self.config.pdb
        
        if config.use_deployment_file_access:
            logger.debug("Using deployment file access; no delete needed")
            return
        
        if not has_ssh_config(config):
            logger.debug("SSH config not present; skipping delete")
            return
        
        # pdb_name in upload mode is the full URL; extract subdir and filename
        # Format: {ssh_public_url}/{uuid}/input/{filename}
        base_url = config.ssh_public_url.rstrip('/')
        if pdb_name.startswith(base_url):
            relative_path = pdb_name[len(base_url):].lstrip('/')
            # relative_path is like "{uuid}/input/{filename}"
            parts = relative_path.split('/')
            if len(parts) >= 3:
                remote_subdir = '/'.join(parts[:-1])
                filename = parts[-1]
                ssh_delete(remote_subdir, filename, config)
            else:
                logger.warning(f"Cannot parse remote path from URL: {pdb_name}")
        else:
            logger.debug(f"Delete not applicable for '{pdb_name}'")

    def _fetch_pdb_similarity(self, remote_path: str, entity_types: list[str]) -> dict:
        """
        Execute RCSB structural similarity search.
        
        Args:
            remote_path: URL or path to the PDB file.
            entity_types: Values for the selected_polymer_entity_types filter
                (e.g. ["Protein (only)"], or ["Protein/NA"] for the F-24
                additive mixed-complex query).
            
        Returns:
            JSON response from RCSB API.
            
        Raises:
            IdentifierResolutionError: On request failure.
        """
        required_entity_type = entity_types
        
        request = {
            "query": {
                "type": "group",
                "logical_operator": "and",
                "nodes": [
                    {
                        "type": "terminal",
                        "service": "structure",
                        "parameters": {
                            "value": {"url": remote_path, "format": "pdb"},
                            "similarity_type": "local",
                            "target_search_space": "assembly",
                            "number_of_candidates": 10000
                        }
                    },
                    {
                        "type": "terminal",
                        "service": "text",
                        "parameters": {
                            "attribute": "rcsb_entry_info.selected_polymer_entity_types",
                            "operator": "in",
                            "value": required_entity_type
                        }
                    }
                ]
            },
            "return_type": "entry",
            # F-25: without request_options/paginate, RCSB v2 silently returns
            # only the default 10 rows regardless of number_of_candidates
            # (probed live 2026-10-04: same query -> (464 total, 10 rows) vs
            # (464 total, 100 rows) with rows=100). Match the 10000-candidate
            # intent; the parser reads the whole result_set.
            "request_options": {
                "paginate": {
                    "start": 0,
                    "rows": 10000
                }
            }
        }

        logger.info("RCSB structure search request: similarity_type=local target_search_space=assembly, paginated rows=10000")
        logger.debug(f"Querying RCSB API for '{remote_path}'")
        
        # W3.3 item 1: shared POST with one settle-retry on HTTP response
        # errors (same adhoc staging path as mmcif -> same NFS negative-
        # cache race class; unit-tested in test_mmcif_pdb_route_w33.py).
        return post_rcsb_query(request)

    def _parse_pdb_response(self, response: dict) -> list[tuple[str, float]]:
        """
        Parse RCSB similarity search response.
        
        Args:
            response: Response from RCSB API.
            
        Returns:
            List of (identifier, score*100) tuples.
        """
        if "result_set" not in response:
            return []

        results: list[tuple[str, float]] = []
        for hit in response["result_set"]:
            identifier = hit.get("identifier", "")
            score = hit.get("score", 0.0)
            results.append((identifier, score * 100))
        
        return results

    def _pdb_fetch_similar_structures(self, pdb_path: str, deployment_file_access: bool) -> list[tuple[str, float]]:
        """
        Execute remote PDB similarity search.
        
        Args:
            pdb_path: Path to local PDB file.
            deployment_file_access: If True, file is accessible via API without upload.
            
        Returns:
            List of (PDB ID, similarity percentage) tuples.
        """
        logger.debug(f"Resolving PDB similarity search for '{pdb_path}'")

        if deployment_file_access:
            # W3.2 item 3 (A9): prefer the run-independent adhoc URL —
            # the legacy /files/{curr_uuid}/input/{filename} URL 404s for
            # every Celery-dispatched corpus run (run dir not under the
            # API's BAT3_RUNS_DIR, so the /files StaticFiles mount cannot
            # serve it) and whenever safe_tmp_dir fell back to the worker
            # pod's local /tmp. Same fix shape as mmCIF BH-044.
            remote_path = self._stage_adhoc_url(pdb_path)
            if remote_path is None:
                filename = os.path.basename(pdb_path)
                uuid = self.config.pdb.curr_uuid
                if not uuid:
                    logger.warning("PDB query skipped: curr_uuid is empty")
                    return []
                base = self.config.pdb.deployment_file_url.rstrip('/')
                remote_path = f"{base}/files/{uuid}/input/{filename}"
            logger.info(f"PDB query remote_path: {remote_path}")
        else:
            remote_path = self._upload_file(pdb_path)
            if remote_path is None:
                logger.warning("PDB upload not available and deployment file access disabled; skipping search")
                return []
            logger.info(f"PDB upload mode remote_path: {remote_path}")

        base_type = "Protein (only)" if self._protein_mode else "Nucleic acid (only)"
        response = self._fetch_pdb_similarity(remote_path, [base_type])
        similar_structures = self._parse_pdb_response(response)

        # F-24 (2026-10-05, audit): additive mixed-complex channel. When the
        # flag is ON, query the "Protein/NA" entity class as an EXTRA call and
        # APPEND unique hits — the base list above is never modified
        # (additive-invariant; flag default OFF => identical legacy output).
        if getattr(self.config.pdb, "rcsb_include_mixed_complexes", False):
            try:
                addon_response = self._fetch_pdb_similarity(remote_path, ["Protein/NA"])
                addon_hits = self._parse_pdb_response(addon_response)
                seen = {identifier for identifier, _ in similar_structures}
                added = 0
                for identifier, score in addon_hits:
                    if identifier not in seen:
                        similar_structures.append((identifier, score))
                        seen.add(identifier)
                        added += 1
                logger.info(f"F-24 additive Protein/NA query: {len(addon_hits)} hits ({added} new) appended")
            except IdentifierResolutionError as exc:
                # Addon failure must not degrade the base channel
                logger.warning(f"F-24 additive Protein/NA query failed (base results kept): {exc}")

        if not deployment_file_access and remote_path:
            self._delete_file(remote_path)

        return similar_structures

    def _pdb_fetch_identical_structures(self, pdb_path: str, deployment_file_access: bool) -> list[str]:
        """
        Execute remote PDB identity search.
        
        Args:
            pdb_path: Path to local PDB file.
            deployment_file_access: If True, file is accessible via API without upload.
            
        Returns:
            List of PDB identifiers with >= 99.9% similarity.
        """
        # v3.143 (red-team C-01): RETIRED. RCSB Search `score` is rank-
        # normalized per result set — the top hit is ALWAYS 1.0 and the last
        # 0.5, independent of actual structural closeness (live probes:
        # AF-Q5VSL9 model -> '7WO9' at 1.0 with no true PDB match; 1UBQ query
        # -> the real near-copy 1UBI at 0.9953, BELOW this gate). Deriving
        # identity from score*100 >= 99.9 therefore minted "verified identity"
        # PDB rows for every query, bumped n_id/belief, and (via the
        # identity-hits-present short-circuit) suppressed the similarity
        # phase entirely. Until identity is defined on an absolute measure
        # (TM-score/RMSD or strict_shape_match + sequence check), structure
        # channels contribute similarity ranks only — as Foldseek already
        # does. The similarity list still flows in full.
        logger.debug(
            f"PDB identity search skipped for '{pdb_path}': rank-normalized "
            f"RCS B scores are not an absolute identity measure (C-01)")
        return []


class PDBStructResolverProtein(PDBStructResolver):
    """PDB structure resolver for protein structures."""
    
    def __init__(self, config: RunConfig) -> None:
        """Initialize PDB structure resolver for proteins."""
        super().__init__(config, as_protein=True, as_nucleotide=False)


class PDBStructResolverNucleotide(PDBStructResolver):
    """PDB structure resolver for nucleotide structures."""
    
    def __init__(self, config: RunConfig) -> None:
        """Initialize PDB structure resolver for nucleotides."""
        super().__init__(config, as_protein=False, as_nucleotide=True)

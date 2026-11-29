"""Worker functions for parallel pipeline execution."""

from __future__ import annotations

import json
import logging
import types
from typing import Any

logger = logging.getLogger("base")


class MockResidueAtoms:
    """Mock atoms container for a single residue.
    
    Supports iteration over atoms, length, and attribute access for lists.
    """
    
    def __init__(self, atom_indices, snapshot):
        self._indices = atom_indices
        self._snapshot = snapshot
        
    def __iter__(self):
        for i in self._indices:
            yield types.SimpleNamespace(
                index=i,
                name=self._snapshot.names[i],
                element=self._snapshot.elements[i] if i < len(self._snapshot.elements) else "",
                position=self._snapshot.positions[i] if i < len(self._snapshot.positions) else [0.0, 0.0, 0.0],
                resid=self._snapshot.resids[i] if i < len(self._snapshot.resids) else 1,
                resname=self._snapshot.resnames[i] if i < len(self._snapshot.resnames) else "UNK",
                segid=self._snapshot.segids[i] if i < len(self._snapshot.segids) else "",
            )
    
    def __len__(self):
        return len(self._indices)
    
    @property
    def indices(self):
        return self._indices
    
    @property
    def names(self):
        return [self._snapshot.names[i] for i in self._indices]
    
    @property
    def elements(self):
        return [self._snapshot.elements[i] for i in self._indices]
    
    @property
    def positions(self):
        return [self._snapshot.positions[i] for i in self._indices] if len(self._indices) > 0 else []


class MockResidues:
    """Mock residues container that supports iteration.
    
    Provides per-residue properties matching MDAnalysis Residues interface.
    """
    
    def __init__(self, resnames, resids, residue_list):
        self._residue_list = residue_list
        # Build per-residue properties from residue_list
        self._resnames = [r.resname for r in residue_list]
        self._resids = [r.resid for r in residue_list]
        self._resnums = [getattr(r, 'resnum', i + 1) for i, r in enumerate(residue_list)]
    
    def __iter__(self):
        return iter(self._residue_list)
    
    def __len__(self):
        """Return number of residues."""
        return len(self._residue_list)
    
    @property
    def resnames(self):
        """Per-residue list of residue names."""
        return self._resnames
    
    @property
    def resids(self):
        """Per-residue list of residue IDs."""
        return self._resids
    
    @property
    def resnums(self):
        """Per-residue list of residue numbers (sequential if not available)."""
        return self._resnums


class MockAtomGroup:
    """Mock AtomGroup for signature generation in worker processes.
    
    Provides the same convenience attributes as MDAnalysis AtomGroup:
    - segids, resnames, resids, names, elements, masses, positions
    - n_residues, n_atoms
    - resindices (per-atom residue index mapping)
    - atoms, residues, bonds (containers)
    """
    
    def __init__(self, snapshot):
        import numpy as np
        
        self.snapshot = snapshot
        
        # Store arrays for convenience properties
        self._segids = snapshot.segids
        self._resnames = snapshot.resnames
        self._resids = snapshot.resids
        self._names = snapshot.names
        self._elements = snapshot.elements
        self._masses = np.array(snapshot.masses, dtype=np.float64)
        self._positions = np.array(snapshot.positions, dtype=np.float32)
        self._atom_indices = np.array(snapshot.atom_indices, dtype=np.int64)
        self._n_atoms = snapshot.atom_count
        self._n_residues = snapshot.residue_count
        
        # Build resindices: per-atom residue index
        # Maps each atom to its residue index (0-based, sequential per unique resid)
        resid_to_resindex = {}
        resindices = []
        ri = 0
        for resid in snapshot.resids:
            if resid not in resid_to_resindex:
                resid_to_resindex[resid] = ri
                ri += 1
            resindices.append(resid_to_resindex[resid])
        self._resindices = np.array(resindices, dtype=np.int64)
        
        # Build bonds - shape (n_bonds, 2), not transposed
        if snapshot.bonds:
            bond_array = np.array(snapshot.bonds, dtype=np.int64)  # shape (n_bonds, 2)
        else:
            bond_array = np.empty((0, 2), dtype=np.int64)  # correct empty shape
        self._bonds = types.SimpleNamespace(indices=bond_array)
        
        self._atoms = types.SimpleNamespace(
            indices=self._atom_indices,
            ids=self._atom_indices,  # fallback: ids = indices
            elements=self._elements,
            names=self._names,
            positions=self._positions,
            masses=self._masses,
            segids=self._segids,
            resids=self._resids,
            resnums=np.array(self._resids, dtype=np.int64),  # F-N1d: topology-less PDB uses atoms.resnums
            resnames=self._resnames,
            resindices=self._resindices,
            n_atoms=self._n_atoms,
            bonds=self._bonds,  # expose bonds on atoms too
        )
        
        # Build residue list
        resid_to_data = {}
        for i, (resid, resname) in enumerate(zip(snapshot.resids, snapshot.resnames)):
            if resid not in resid_to_data:
                resid_to_data[resid] = {'resname': resname, 'atom_indices': []}
            resid_to_data[resid]['atom_indices'].append(i)
        
        residue_list = []
        for resindex, (resid, data) in enumerate(sorted(resid_to_data.items())):
            residue_list.append(types.SimpleNamespace(
                resid=resid,
                resname=data['resname'],
                resindex=resindex,  # F-N1d: backbone-selector PDB path consumes residue.resindex
                atoms=MockResidueAtoms(data['atom_indices'], snapshot),
            ))
        
        self._residues = MockResidues(
            resnames=snapshot.resnames,
            resids=snapshot.resids,
            residue_list=residue_list
        )
    
    # Convenience properties matching MDAnalysis AtomGroup interface
    @property
    def segids(self):
        """Segment IDs for each atom."""
        return self._segids
    
    @property
    def resnames(self):
        """Residue names for each atom."""
        return self._resnames
    
    @property
    def resids(self):
        """Residue IDs for each atom."""
        return self._resids

    @property
    def resnums(self):
        """Residue numbers for each atom (MDAnalysis parity: per-atom resnum == resid here)."""
        import numpy as _np
        return _np.array(self._resids, dtype=_np.int64)
    
    @property
    def names(self):
        """Atom names for each atom."""
        return self._names
    
    @property
    def elements(self):
        """Element symbols for each atom."""
        return self._elements
    
    @property
    def masses(self):
        """Atomic masses for each atom."""
        return self._masses
    
    @property
    def positions(self):
        """3D coordinates for each atom (numpy array)."""
        return self._positions
    
    @property
    def resindices(self):
        """Per-atom residue index (0-based, sequential)."""
        return self._resindices
    
    @property
    def n_atoms(self):
        """Number of atoms."""
        return self._n_atoms
    
    @property
    def n_residues(self):
        """Number of residues."""
        return self._n_residues
    
    @property
    def atoms(self):
        """Atoms container with same attributes as self."""
        return self._atoms
    
    @property
    def residues(self):
        """Residues container."""
        return self._residues
    
    @property
    def bonds(self):
        """Bonds container."""
        return self._bonds
    
    def write(self, path, format="mmCIF"):
        """Write mock atom data to file.
        
        Args:
            path: Output file path.
            format: Output format (only "mmCIF" supported).
        """
        if format.lower() != "mmcif":
            raise ValueError(f"Unsupported format: {format}. Only mmCIF is supported.")
        
        # Build mmCIF content
        lines = []
        lines.append("data_mock")
        lines.append("")
        lines.append("_atom_site.group_PDB atom")
        lines.append("")
        
        # Collect unique residue info
        resid_to_resname = {}
        for i, (resid, resname, segid) in enumerate(zip(self._resids, self._resnames, self._segids)):
            if resid not in resid_to_resname:
                resid_to_resname[resid] = (resname, segid)
        
        # Build atom_site loop
        lines.append("loop_")
        lines.append("_atom_site.id")
        lines.append("_atom_site.label_atom_id")
        lines.append("_atom_site.label_comp_id")
        lines.append("_atom_site.label_asym_id")
        lines.append("_atom_site.Cartn_x")
        lines.append("_atom_site.Cartn_y")
        lines.append("_atom_site.Cartn_z")
        lines.append("_atom_site.label_element_symbol")
        
        for i in range(self._n_atoms):
            atom_id = i + 1
            atom_name = self._names[i] if i < len(self._names) else f"ATOM{i}"
            resid = self._resids[i] if i < len(self._resids) else 1
            resname, segid = resid_to_resname.get(resid, ("UNK", "A"))
            pos = self._positions[i] if i < len(self._positions) else [0.0, 0.0, 0.0]
            element = self._elements[i] if i < len(self._elements) and self._elements[i] else "C"
            
            lines.append(f"{atom_id} {atom_name} {resname} {segid} {pos[0]:.3f} {pos[1]:.3f} {pos[2]:.3f} {element}")
        
        lines.append("")
        lines.append("#")
        
        with open(path, 'w') as f:
            f.write("\n".join(lines))




def _reconstruct_fragment(snapshot):
    """B-18 (red-team 4.10): rebuild a REAL MDAnalysis AtomGroup from a
    snapshot so the parallel worker runs the identical generator code path
    as the serial pipeline. The MockAtomGroup approximations (resid-keyed
    residue grouping that merged same-numbered chains, ids=indices, cross
    bonds kept with global indices, divergent mmCIF schema) are retired.
    """
    import numpy as np
    from MDAnalysis import Universe

    n = int(snapshot.atom_count)
    # canonical snapshots carry per-atom arrays; legacy hand-built ones may
    # store per-residue/per-segment scalars — normalize both shapes
    raw_ri = getattr(snapshot, "atom_resindices", None)
    if raw_ri and len(raw_ri) == n:
        remap: dict[int, int] = {}
        arr = []
        for r in raw_ri:
            ri = int(r)
            if ri not in remap:
                remap[ri] = len(remap)
            arr.append(remap[ri])
    elif len(snapshot.resids) == n:
        remap2: dict[int, int] = {}
        arr = []
        for r in snapshot.resids:
            ri = int(r)
            if ri not in remap2:
                remap2[ri] = len(remap2)
            arr.append(remap2[ri])
    else:
        # per-residue resids in a legacy snapshot: contiguous blocks
        arr = []
        resids_list = list(snapshot.resids)
        if resids_list:
            per_res = n / len(resids_list)
            for ri in range(len(resids_list)):
                arr.extend([ri] * int(round(per_res)))
            arr = (arr + [len(resids_list) - 1] * n)[:n]
        else:
            arr = [0] * n
    n_res = max(arr) + 1 if arr else max(int(snapshot.residue_count) or 1, 1)

    u = Universe.empty(n, n_residues=n_res, n_segments=1,
                       atom_resindex=arr, trajectory=True)
    if any(snapshot.elements):
        u.add_TopologyAttr("elements", [str(e) for e in snapshot.elements])
    if any(snapshot.names):
        names = list(snapshot.names)
        if len(names) != n:
            names = (names + [""] * n)[:n]
        u.add_TopologyAttr("names", [str(x) for x in names])

    # per-residue attributes: first-atom-of-residue for per-atom arrays,
    # direct indexing for per-residue arrays
    first_atom = {}
    for i, ri in enumerate(arr):
        first_atom.setdefault(ri, i)

    def _per_residue(values, default):
        values = list(values) if values else []
        if len(values) == n:
            return [values[first_atom[r]] for r in range(n_res)]
        if len(values) >= n_res:
            return values[:n_res]
        return ([values[0]] if values else [default]) * n_res

    u.add_TopologyAttr("resnames", [str(x) for x in
                                    _per_residue(snapshot.resnames, "UNK")])
    _res_ids = [int(x) for x in _per_residue(snapshot.resids, 1)]
    u.add_TopologyAttr("resids", _res_ids)
    # writers (topology_less/mmcif) key on resums as well
    try:
        u.add_TopologyAttr("resnums", list(_res_ids))
    except Exception:
        pass
    segid = str(snapshot.segids[0]) if snapshot.segids else "SEG"
    u.add_TopologyAttr("segids", [segid])
    if any(snapshot.masses) and len(snapshot.masses) == n:
        u.add_TopologyAttr("masses", [float(m) for m in snapshot.masses])
    if (getattr(snapshot, "atom_chain_ids", None)
            and len(snapshot.atom_chain_ids) == n):
        u.add_TopologyAttr("chainIDs", [str(c) for c in snapshot.atom_chain_ids])

    # bonds: snapshot carries universe indices; keep intra-fragment bonds
    # and remap to local positions (B-08 semantics for free)
    pos_of = {int(g): i for i, g in enumerate(snapshot.atom_indices)}
    intra = []
    for a1, a2 in snapshot.bonds:
        p1 = pos_of.get(int(a1))
        p2 = pos_of.get(int(a2))
        if p1 is not None and p2 is not None:
            intra.append((p1, p2))
    if intra:
        u.add_bonds(intra)

    u.atoms.positions = np.array(snapshot.positions, dtype=np.float32)
    return u.atoms


def _generate_signatures_worker(item: tuple) -> dict[str, Any]:
    """Worker function for parallel signature generation.
    
    Args:
        item: Tuple of (snapshot_dict, config_dict) where snapshot_dict is
              a dict representation of SegmentSignatureSnapshot.
              
    Returns:
        Dict with segment_name, generated signatures, attempted generators, and errors.
        Never returns None - errors are collected in the 'errors' field.
    """
    try:
        from ..config.loader import RunConfig
        from ..signatures.registry import get_default_generators
        from ..signatures.snapshot import SegmentSignatureSnapshot
        
        snapshot_dict, config_dict = item
        deadline_epoch = config_dict.pop("_stage_deadline_epoch", None) if isinstance(config_dict, dict) else None
        dbo_run_id = config_dict.pop("_dbo_run_id", None) if isinstance(config_dict, dict) else None
        if dbo_run_id:
            # W3 BH-053: keep the DBO ladder budget scoped to THIS run
            from ..signatures.generators._perceive_cache import set_dbo_run_id
            set_dbo_run_id(dbo_run_id)
        snapshot = SegmentSignatureSnapshot(**snapshot_dict)
        config = RunConfig.from_dict(config_dict)
        if deadline_epoch is not None and __import__("time").time() > deadline_epoch:
            return {"segment_name": snapshot.segment_name, "generated": {}, "attempted": [],
                    "errors": [{"generator": "worker", "error": "stage_time_budget exceeded before start"}]}
        
        # B-18: REAL reconstructed AtomGroup (production-identical path);
        # variable name kept so the generator loop below is untouched
        mock_fragment = _reconstruct_fragment(snapshot)
        
        # Reconstruct mock facade
        mock_facade = _build_mock_facade(snapshot)
        
        # Reconstruct mock instance
        mock_instance = _build_mock_instance(snapshot)
        
        # Get generators
        generators = get_default_generators(config.signatures)
        
        generated = {}
        attempted = []
        errors = []
        
        from . import _generation_order, _in_registry_order, _polymer_chemistry_suppressed  # B1 (BH-042)
        for generator in _generation_order(generators):
            if _polymer_chemistry_suppressed(mock_instance, generator.name):
                continue
            if deadline_epoch is not None and __import__("time").time() > deadline_epoch:
                errors.append({"generator": generator.name, "error": "stage_time_budget exceeded mid-segment"})
                break
            try:
                if generator.is_applicable(mock_instance, mock_fragment, mock_facade):
                    attempted.append(generator.name)
                    sig = generator.generate(mock_instance, mock_fragment, mock_facade)
                    if isinstance(sig, dict):
                        # B-05 (red-team 4.6): per-chain fasta emission
                        for _label, _val in sig.items():
                            if _val:
                                generated[f"{generator.name}[{_label}]"] = _val
                    elif sig is not None:
                        generated[generator.name] = sig
            except Exception as e:
                errors.append({"generator": generator.name, "error": str(e)})
                continue
        
        return {
            "segment_name": snapshot.segment_name,
            "generated": _in_registry_order(generated, generators),
            "attempted": attempted,
            "errors": errors,
        }
    except Exception as e:
        return {"segment_name": "unknown", "generated": {}, "attempted": [], "errors": [{"generator": "worker", "error": str(e)}]}


def _build_mock_facade(snapshot: Any) -> types.SimpleNamespace:
    """Build a mock LoadedUniverse facade from snapshot.
    
    Args:
        snapshot: SegmentSignatureSnapshot.
        
    Returns:
        SimpleNamespace mimicking LoadedUniverse.
    """
    from ..loader.universe_facade import SegmentProperties
    
    props = SegmentProperties(
        atom_count_total=snapshot.atom_count,
        atom_count_fragment=snapshot.atom_count,
        residue_count=snapshot.residue_count,
        bond_count_total=len(snapshot.bonds),
        bond_count_fragment=len(snapshot.bonds),
        molecule_count=snapshot.copy_number,
        flags=snapshot.flags,
    )
    
    # Get the primary segid (first unique segid) for segment lookup
    primary_segid = snapshot.segids[0] if snapshot.segids else ""
    
    def get_segment_properties(segment_name: str) -> SegmentProperties:
        # Accept both the full segment_name and the primary segid
        if segment_name == snapshot.segment_name or segment_name == primary_segid:
            return props
        raise KeyError(f"Segment {segment_name} not found")
    
    return types.SimpleNamespace(
        get_segment_properties=get_segment_properties,
    )


def _build_mock_instance(snapshot: Any) -> Any:
    """Build a mock MoleculeInstance from snapshot.
    
    Args:
        snapshot: SegmentSignatureSnapshot.
        
    Returns:
        SimpleNamespace mimicking MoleculeInstance.
    """
    from ..molecules.instances import MoleculeType
    
    mol_type = MoleculeType(snapshot.molecule_type)
    
    return types.SimpleNamespace(
        instance_id=snapshot.instance_id,
        atom_indices=snapshot.atom_indices,
        residue_indices=list(range(snapshot.residue_count)),
        segment_ids=[snapshot.segment_name],
        chain_ids=snapshot.chain_ids,
        resids=snapshot.resids,
        resnames=snapshot.resnames,
        molecule_type=mol_type,
        copy_number=snapshot.copy_number,
        atom_count=snapshot.atom_count,
        element_composition=snapshot.element_composition,
    )


def _identify_molecules_worker(item: tuple) -> dict[str, Any]:
    """Worker function for parallel identification.
    
    Args:
        item: Tuple of (fragment_name, signatures_dict, config_dict,
              signature_type_map, existing_identifiers).
              signatures_dict maps generator_name -> signature string.
              existing_identifiers is the persisted identifiers/{fragment}
              blob (or {}), seeded so overwrite_existing skip behaves exactly
              like the serial path.

    Returns:
        Flat dict mapping result paths to values, plus attempted lists and errors.
        Never returns None - errors are collected in the 'errors' field.

    F-15 (2026-10-04): this worker now DELEGATES to
    IdentifierResolutionManager.resolve() per generator/signature against a
    temp ResultsManager (verify-worker pattern). The previous inline fork of
    the identity/similarity loops lacked the PubChem circuit breaker and the
    overwrite_existing skip and re-owned the canonical type map; serial and
    parallel paths now share a single implementation.
    """
    try:
        from ..config.loader import RunConfig
        from ..identification.registry import get_default_resolvers, IdentifierRegistry
        from ..identification.cache_manager import ResolverCache
        from ..identification.resolution_manager import IdentifierResolutionManager
        from ..results.results_manager import ResultsManager
        import tempfile
        import os
        import time as _time

        fragment_name, signatures_dict, config_dict, sig_type_map, existing_identifiers = item
        deadline_epoch = config_dict.pop("_stage_deadline_epoch", None) if isinstance(config_dict, dict) else None
        config = RunConfig.from_dict(config_dict)
        if deadline_epoch is not None and _time.time() > deadline_epoch:
            return {"fragment_name": fragment_name, "results": {},
                    "errors": [{"resolver": "worker", "generator": "", "error": "stage_time_budget exceeded before start"}]}

        # Create local instances
        resolvers = get_default_resolvers(config)
        registry = IdentifierRegistry(resolvers)
        cache = ResolverCache(config)
        manager = IdentifierResolutionManager(registry, config, signature_type_map=sig_type_map)

        # Temp ResultsManager (verify-worker pattern) as resolve()'s receiver.
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w") as f:
            temp_path = f.name
            json.dump({"pipeline_name": "identify_worker", "data": {}}, f)

        try:
            tmp_mgr = ResultsManager(temp_path)

            # Seed pre-existing identifiers so the resolve() overwrite_existing
            # skip fires exactly as in the serial path (which resolves into the
            # real ResultsManager carrying prior-run blobs).
            if existing_identifiers:
                tmp_mgr.set_data(f"identifiers/{fragment_name}", existing_identifiers)

            # Snapshot seeded content (flattened at blob granularity) so the
            # flat output only carries paths this run actually (re)wrote.
            def _blob_flatten(block: Any) -> dict:
                flat: dict[str, Any] = {}
                if not isinstance(block, dict):
                    return flat
                for gen_name, gen_entries in block.items():
                    if isinstance(gen_entries, dict):
                        for entry_key, entry_val in gen_entries.items():
                            flat[f"{gen_name}/{entry_key}"] = entry_val
                    else:
                        flat[gen_name] = gen_entries
                return flat

            pre_flat = _blob_flatten(existing_identifiers) if existing_identifiers else {}

            errors = []
            seen_type_signature: set[tuple] = set()
            for generator_name, signature in signatures_dict.items():
                if not signature:
                    continue
                if deadline_epoch is not None and _time.time() > deadline_epoch:
                    errors.append({"resolver": "worker", "generator": generator_name,
                                   "error": "stage_time_budget exceeded mid-fragment"})
                    break
                # wave-2 item 9b: two generators can emit the SAME
                # signature for the same segment (e.g. fasta variants);
                # resolve each (signature_type, signature) pair once.
                sig_type = (sig_type_map or {}).get(generator_name)
                pair = (sig_type, signature)
                if pair in seen_type_signature:
                    continue
                seen_type_signature.add(pair)
                manager.resolve(
                    results=tmp_mgr,
                    segment=fragment_name,
                    signature_generator_name=generator_name,
                    signature=signature,
                    cache=cache,
                    working_directory=os.path.dirname(temp_path),
                    errors=errors,
                    deadline_epoch=deadline_epoch,
                )

            # Flatten at blob granularity and drop pre-seeded identical paths:
            # the merge loop writes these into the real ResultsManager with
            # set_data(path, value) - same granularity the serial resolve()
            # uses (whole per-resolver blob + per-generator attempted list).
            out: dict[str, Any] = {}
            after = tmp_mgr.get_data(f"identifiers/{fragment_name}") or {}
            if isinstance(after, dict):
                for gen_name, gen_entries in after.items():
                    if isinstance(gen_entries, dict):
                        for entry_key, entry_val in gen_entries.items():
                            flat_key = f"{gen_name}/{entry_key}"
                            if pre_flat.get(flat_key) == entry_val:
                                continue  # untouched (overwrite-skipped) blob
                            out[f"identifiers/{fragment_name}/{flat_key}"] = entry_val
                    else:
                        out[f"identifiers/{fragment_name}/{gen_name}"] = gen_entries

            return {"fragment_name": fragment_name, "results": out, "errors": errors}
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            for suffix in ("-wal", "-shm"):
                wal_path = temp_path + suffix
                if os.path.exists(wal_path):
                    os.unlink(wal_path)
        
    except Exception as e:
        return {"fragment_name": "unknown", "results": {}, "errors": [{"error": str(e)}]}


def _verify_results_worker(item: tuple) -> dict[str, Any]:
    """Worker function for parallel verification.
    
    Args:
        item: Tuple of (segment, segment_identifiers_data, config_dict,
              segment_signatures_data, segment_properties_data, segments_summary).
              segment_identifiers_data is the data under identifiers/{segment}/.
              segment_signatures_data is the data under signatures/{segment}/ (or None).
              segment_properties_data is universe/segments/{segment}/properties
              (or None) — universe facts consumed by universe-aware verification
              rules (element ground truth reads atom_count_fragment here).
              segments_summary is fragments/segments (or None) — the molecule-type
              summary consumed by the water ground-truth rule (v3.140; same
              minimal-manager gap class as segment_properties_data).

    Returns:
        Dict with segment name, verified_hits list, and errors.
        Never returns None - errors are collected in the 'errors' field.
    """
    # v3.143 (red-team D-14): capture the segment BEFORE the try so failures
    # are attributed to the real segment instead of being filed (and
    # overwritten by each other) under "unknown".
    try:
        segment = item[0]
    except Exception:
        segment = "unknown"
    try:
        from ..config.loader import RunConfig
        from ..verification.manager import VerificationManager
        from ..results.results_manager import ResultsManager
        import tempfile
        import os

        # 6-tuple; tolerate 5-tuples from any stale caller (pre-v3.140 shape)
        if len(item) == 5:
            item = (*item, None)
        segment, segment_identifiers_data, config_dict, segment_signatures_data, segment_properties_data, segments_summary = item
        deadline_epoch = config_dict.pop("_stage_deadline_epoch", None) if isinstance(config_dict, dict) else None
        config = RunConfig.from_dict(config_dict)

        # Create a temporary ResultsManager for this worker
        # This is needed because VerificationManager expects ResultsManager
        with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w') as f:
            temp_path = f.name
            # Initialize with valid JSON structure
            json.dump({"pipeline_name": "verification_worker", "data": {}}, f)
        
        errors = []
        try:
            # Create minimal results manager with just this segment's identifiers
            temp_manager = ResultsManager(temp_path, pipeline_name="verification_worker")
            
            # Set up the identifiers data for this segment
            if segment_identifiers_data:
                for key, value in segment_identifiers_data.items():
                    temp_manager.set_data(f"identifiers/{segment}/{key}", value)
            
            # Set up the signatures data for this segment (needed for chemical verification gates)
            if segment_signatures_data:
                temp_manager.set_data(f'signatures/{segment}', segment_signatures_data)

            # Set up the universe properties for this segment (needed by
            # universe-aware verification rules; element ground truth reads
            # atom_count_fragment from here). None = pre-fix behavior (no facts).
            if segment_properties_data:
                temp_manager.set_data(f"universe/segments/{segment}/properties", segment_properties_data)
            # Water ground-truth rule (v3.140): same document-the-gap pattern as
            # segment_properties_data above — verification reads fragments/segments
            # for segment typing; without threading it, water segments silently
            # verify as generic chemicals (observed run 99abca31: TIP3 produced
            # 67 verified duplicates instead of 1 pinned water identity).
            if segments_summary is not None:
                temp_manager.set_data("fragments/segments", segments_summary)
            
            # Create VerificationManager and run verification
            manager = VerificationManager(config)
            manager.verify_all(temp_manager, deadline_epoch=deadline_epoch)

            # Extract verified hits
            verified_hits = temp_manager.get_data(f"verification/{segment}/verified_hits", [])
            # v3.143 (red-team E-01/D-04): propagate the budget-cut marker so
            # the step can set budget_hit on the PARALLEL path too (it
            # previously only ever fired on the serial path).
            partial = bool(temp_manager.get_data(f"verification/{segment}/partial", False))
            # red-team wave-2 (item 1c): forward counted annotation-scorer
            # failures — the temp manager is discarded, the step aggregates.
            ann_scorer_errors = temp_manager.get_data(
                "verification/_meta/annotation_scorer_errors", {}) 
            return {
                "segment": segment,
                "verified_hits": verified_hits,
                "partial": partial,
                "annotation_scorer_errors": ann_scorer_errors,
                "errors": errors,
            }
        finally:
            # Clean up temp file
            if os.path.exists(temp_path):
                os.unlink(temp_path)
            # Also clean up WAL/SHM files if they exist
            for suffix in ['-wal', '-shm']:
                wal_path = temp_path + suffix
                if os.path.exists(wal_path):
                    os.unlink(wal_path)
                    
    except Exception as e:
        return {"segment": segment, "verified_hits": [], "partial": False,
                "errors": [{"error": str(e)}]}

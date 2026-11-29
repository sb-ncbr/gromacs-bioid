from __future__ import annotations

import configparser
import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Union, get_type_hints


def _apply_deployment_env_overrides(config: "RunConfig") -> None:
    """Apply deployment-specific env overrides to a loaded RunConfig.

    DEPLOYMENT_FILE_URL: public base URL at which THIS deployment's /files
    endpoint serves run inputs (used by RCSB structure-search resolvers).
    The hardcoded default points to the main production instance
    (bioid.dyn.cloud.e-infra.cz); other deployments (e.g. bioid-ceitec) MUST
    override or the resolver URLs 404 for this instance's uuids and structure
    search silently dies (N1 audit, 2026-10-03, W2/F-N1a). Env wins when set;
    ini value is used otherwise.
    """
    url = os.environ.get("DEPLOYMENT_FILE_URL")
    if url:
        config.pdb.deployment_file_url = url.rstrip("/")
    adhoc = os.environ.get("BAT3_ADHOC_DIR")
    if adhoc:
        config.pdb.adhoc_files_dir = adhoc


@dataclass
class LoaderConfig:
    tpr_resid_from_one: bool = True
    guess_missing_elements: bool = True
    guess_missing_masses: bool = True
    guess_missing_names: bool = True
    guess_missing_bonds: bool = False
    quick_structure_search: bool = True
    element_mass_tolerance: float = 0.01
    bond_guess_vdw_factor: float = 0.55
    # Periodic boundary unwrapping options (default-on)
    unwrap_periodic_boundaries: bool = True
    unwrap_compound: str = "fragments"
    unwrap_reference: str = "com"
    unwrap_selection: str = "all"
    unwrap_guess_bonds_if_missing: bool = True
    unwrap_warn_if_jumps_detected: bool = True
    unwrap_max_bond_length_factor: float = 0.5
    unwrap_max_backbone_gap: float = 10.0


@dataclass
class ExecutorConfig:
    n_threads: int = 10
    tps: int = 100
    emit_queue_stats: bool = True
    # Parallelism feature toggles (default False for backward compatibility)
    signatures_parallel: bool = False
    identifiers_parallel: bool = False
    verification_parallel: bool = False


@dataclass
class TaskTimeoutConfig:
    global_timeout_s: int = 600
    input_timeout_s: int = 5
    create_timeout_s: int = 5
    load_timeout_s: int = 300
    signatures_timeout_s: int = 2400
    identifiers_timeout_s: int = 1200
    summarize_timeout_s: int = 1200
    metadata_timeout_s: int = 1200


@dataclass
class SignaturesConfig:
    overwrite_existing: bool = False
    generation_attempts: int = 10
    smiles_maximum_number_of_atoms: int = 250
    # B-14 (red-team 4.1): soft cap for a single RDKit perceive build (s);
    # 0 disables. Hard subprocess cap lives in the 4.3 deadline plumbing.
    perceive_timeout_s: int = 300
    fasta_map_determine_sequence_partial_mode: bool = False
    fasta_map_determine_sequence_strict_mode: bool = False
    name_minimum_length: int = 1
    # feature toggles
    smiles: bool = True
    smiles_not_sanitized: bool = True
    atom: bool = True
    fasta_map_protein: bool = True
    fasta_map_nucleic: bool = True
    fasta_resname_protein: bool = True
    fasta_resname_nucleic: bool = True
    fasta_parent_nucleic: bool = True  # GitHub #9
    pdb_protein: bool = True
    pdb_nucleic: bool = True
    pdb_not_sanitized_protein: bool = True
    pdb_not_sanitized_nucleic: bool = True
    pdb_backbone_protein: bool = True
    pdb_backbone_nucleic: bool = True
    pdb_backbone_not_sanitized_protein: bool = True
    pdb_backbone_not_sanitized_nucleic: bool = True
    topology_less_pdb: bool = True
    ca_only_pdb: bool = True
    name_chain: bool = True
    name_molecule: bool = True
    name_segment: bool = True
    fingerprint: bool = True
    # new signature generators
    inchi_key: bool = True
    inchi_key_standardized: bool = True  # 2026-11-29: neutral canonical tautomer
    morgan_fingerprint: bool = True
    selfies: bool = True
    skeleton_fp: bool = True
    resname: bool = True
    molecular_formula: bool = True
    molecular_formula_heavy: bool = True
    tdi: bool = True
    lipid_shorthand: bool = True
    glycan_composition: bool = True
    mmcif: bool = True
    # Enhanced nucleic acid recognition (wave-7): liberal resname patterns
    # (D- deoxy prefix, [3|5] terminal codes such as DA3/RG5) plus a
    # structural sugar-phosphate fallback guarded by a mandatory
    # cross-residue phosphodiester bond. Default on; set to "no" to restore
    # bit-for-bit pre-wave-7 classification semantics.
    enhanced_nucleic_acid_recognition: bool = True


@dataclass
class IdentifiersConfig:
    overwrite_existing: bool = False
    blast_pdb_protein: bool = True
    blast_pdb_protein_similarity: bool = True
    blast_uniprot: bool = True
    blast_uniprot_similarity: bool = True
    blast_nr_protein: bool = True
    blast_nr_protein_similarity: bool = True
    blast_swissprot_protein: bool = True
    blast_swissprot_protein_similarity: bool = True
    blast_pdb_nucleic: bool = True
    blast_pdb_nucleic_similarity: bool = True
    # 2026-11-22: dc-megablast against pdbnt with N-aware identity (modified
    # bases are N in PDB SEQRES), next to blast_pdb_nucleic. Declared OFF so
    # configs that do not name it (the MDDBR evaluation's config_shared.ini)
    # are unchanged; config.ini turns it on.
    blast_pdb_nucleic_dc: bool = False
    blast_pdb_nucleic_dc_similarity: bool = False
    blast_core_nt: bool = True
    blast_core_nt_similarity: bool = True
    blast_nt: bool = True
    blast_nt_similarity: bool = True
    pdb_struct_protein: bool = True
    pdb_struct_protein_similarity: bool = True
    pdb_struct_nucleotide: bool = True
    pdb_struct_nucleotide_similarity: bool = True
    alphafind_struct: bool = True
    alphafind_struct_similarity: bool = True
    chembl_struct: bool = True
    chembl_struct_similarity: bool = True
    pubchem_struct: bool = True
    pubchem_struct_similarity: bool = True
    atom: bool = True
    atom_similarity: bool = False
    idsm_pubchem: bool = True
    idsm_pubchem_similarity: bool = True
    idsm_chembl: bool = True
    idsm_chembl_similarity: bool = True
    idsm_chebi: bool = True
    idsm_chebi_similarity: bool = True
    name_ccd: bool = True
    name_ccd_similarity: bool = False
    name_maps: bool = True
    name_maps_similarity: bool = False
    name_manual: bool = True
    name_manual_similarity: bool = False
    # F-21 completion (2026-10-04): these 8 resolvers previously had NO
    # declared fields, so ini keys naming them were silently ignored (the
    # loader only honors declared dataclass fields). Defaults mirror the
    # historical getattr(..., True) fallback -> zero behavior change.
    formula_pubchem: bool = True
    formula_pubchem_similarity: bool = True
    formula_hfamily: bool = True
    formula_hfamily_similarity: bool = True
    inchikey_pubchem: bool = True
    inchikey_pubchem_similarity: bool = True
    inchikey_self: bool = True
    inchikey_self_similarity: bool = True
    mmcif_struct: bool = True
    mmcif_struct_similarity: bool = True
    # Corpus c13 item 2 / ruling D2: how evidence from structure-search
    # resolvers (mmcif_struct, pdb_struct_*, foldseek_3di, alphafind_struct)
    # may shape scores. "full" (default; current paper-run semantics): a
    # structure match counts as a full corroborating source in consensus
    # diversity and belief. "tiebreak": structure sources are stripped from
    # scoring so they can only order sequence-identical equal-consensus
    # entries, never raise one. Introduced for the 397 A/B; changing the
    # default requires a measurement.
    mmcif_struct_mode: str = "full"
    foldseek_3di: bool = True
    foldseek_3di_similarity: bool = True
    lipid_maps: bool = True
    lipid_maps_similarity: bool = True
    glycan_composition: bool = True
    glycan_composition_similarity: bool = True
    # Offline-PUG formula fallback (ChEMBL REST exact-formula). Enable in
    # production config while PubChem is cluster-blocked (503 since 2026-09-12),
    # or per-run via VALIDATION_SKIP_PUG=1. Default off: zero behavior change
    # when PUG is healthy.
    formula_chembl: bool = False
    # Local PubChem mirror (formula/CID/InChIKey lookups from on-PVC SQLite;
    # docs/PLAN_PUBCHEM_MIRROR.md). Default on: auto-degrades with one warning
    # when the DB file is absent at pubchem.local_db_path.
    formula_local: bool = True
    # Supplementary databases (2026-11-09, UI runs). Declared OFF so a config
    # that does not name them (the MDDBR evaluation's config_shared.ini)
    # enables nothing new: an undeclared toggle would read as ON through the
    # resolver's getattr(..., True) default. config.ini turns them on. They
    # run in a second identify pass after every existing resolver
    # (identification/supplementary.py), so they can only add evidence.
    blast_uniref50: bool = False
    blast_uniref50_similarity: bool = False
    foldseek_pdb: bool = False
    foldseek_pdb_similarity: bool = False
    swisslipids: bool = False
    swisslipids_similarity: bool = False
    chebi_local: bool = False
    chebi_local_similarity: bool = False
    # SIFTS: UniProt accessions of identity-matched PDB chains.
    # "corroborate" adds them as UniProt candidates (PDB sequence evidence);
    # "xref" only records the cross-reference, scores untouched.
    sifts_uniprot: bool = False
    sifts_mode: str = "corroborate"
    # Comma-separated resolver names moved from the first identify pass to
    # the end of the second one: they run after every other search on every
    # segment, on what is left of the stage budget, so a slow database (nr
    # at a long per-search limit) cannot starve the searches after it.
    # Empty = historical order (the evaluation configs do not set it).
    deferred_resolvers: str = ""
    # Skip a deferred resolver for a segment that a first-pass search already
    # matched exactly (>= 0.99 identity and coverage): nr/nt/core_nt then only
    # re-find the same sequence. No effect when nothing is deferred.
    skip_deferred_on_exact: bool = True
    # 2026-11-23: search nt only for a segment core_nt (its curated subset)
    # found nothing for; nt then runs after the other deferred databases.
    blast_nt_only_without_core_nt: bool = True
    # Local SQLite indexes (scripts/build_reference_indexes.py,
    # k8s/reference-indexes-job.yaml). A missing file = resolver inactive.
    sifts_db: str = "/app/databases/sifts/sifts.sqlite"
    swisslipids_db: str = "/app/databases/swisslipids/swisslipids.sqlite"
    chebi_db: str = "/app/databases/chebi/chebi.sqlite"


@dataclass
class BlastConfig:
    blastp_exec: str = "/usr/bin/blastp"
    blastn_exec: str = "/usr/bin/blastn"
    nr_aa_db: str = "/app/databases/nr/nr"           # non-redundant protein
    swissprot_aa_db: str = "/app/databases/swissprot/swissprot"  # curated protein
    pdb_aa_db: str = "/app/databases/pdbaa/pdbaa"       # PDB protein sequences
    # UniRef50 (supplementary, blast_uniref50): own threads and per-search
    # limit, so enabling it changes nothing for the other BLAST databases.
    uniref50_aa_db: str = "/app/databases/uniref50/uniref50"
    uniref50_num_threads: int = 1
    uniref50_timeout_s: int = 900
    pdb_nt_db: str = "/app/databases/pdbnt/pdbnt"       # PDB nucleotide sequences
    core_nt_db: str = "/app/databases/core_nt/core_nt"    # core nucleotide
    nt_db: str = "/app/databases/nt/nt"              # full nucleotide
    blastp_num_threads: int = 1
    blastn_num_threads: int = 1
    max_target_seqs: int = 500
    timeout_s: int = 300
    # Per-search limit for the NCBI nr / nt / core_nt databases (0 = timeout_s).
    # Run budgets grow by it when one of them is on (pipeline_steps).
    ncbi_timeout_s: int = 0
    # BLAST services with an NVMe copy of one database (blast_service_client):
    # a search goes there when the service is ready with the same release,
    # otherwise it runs on NFS. Empty = always NFS.
    nr_service_url: str = ""
    nt_service_url: str = ""
    core_nt_service_url: str = ""
    uniref50_service_url: str = ""
    local_instance_run_short_search_if_under_X_residues: int = 30
    exact_match_max_evalue: float = 1e-50
    exact_match_min_bits: int = 51
    exact_match_min_identity_p: float = 0.99
    exact_match_min_query_cov_p: float = 0.99
    similarity_match_max_evalue: float = 0.1
    similarity_match_min_bits: int = 20
    similarity_match_min_identity_p: float = 0.4
    similarity_match_min_query_cov_p: float = 0.15


@dataclass
class ChemblConfig:
    similarity_threshold: int = 60
    # OQ-11 (2026-10-05): local ChEMBL mirror (formula -> CHEMBL_ID lookups;
    # EBI REST dropped formula fields/filters upstream -- proven live
    # 2026-10-05). Mirror pattern identical to pubchem local_db. When the DB
    # file is absent the formula_chembl resolver auto-degrades to the legacy
    # REST path with one warning (which currently soft-fails to [] upstream).
    local_db_path: str = "/app/databases/chembl/current/chembl.sqlite"


@dataclass
class IdsmConfig:
    similarity_threshold: int = 80


@dataclass
class PubchemConfig:
    similarity_threshold: int = 95
    retry_attempts: int = 1
    retry_delay_s: int = 10
    # Local PubChem mirror SQLite (docs/PLAN_PUBCHEM_MIRROR.md); the 'current'
    # symlink is swapped atomically by the build job.
    local_db_path: str = "/app/databases/pubchem/current/pubchem.sqlite"
    # H-family (protonation neighborhood) candidate caps for the LOCAL mirror
    # backend: lookups are free offline, so these replace the PUG etiquette
    # caps (200/variant, 500 total) to cover big isomer families. The F14
    # verification-window rerank bounds the downstream cost.
    hfamily_local_max_per_query: int = 5000
    hfamily_local_max_total: int = 25000


@dataclass
class AlphafindConfig:
    url: str = "https://api.stage.alphafind.dyn.cloud.e-infra.cz/search?limit=50&offset=0&superposition=true"
    retry_count: int = 2
    retry_delay_s: int = 5
    request_timeout_s: int = 30
    poll_interval_s: int = 5
    max_poll_attempts: int = 20




@dataclass
class PDBConfig:
    use_deployment_file_access: bool = True
    deployment_file_url: str = "https://bioid.dyn.cloud.e-infra.cz"
    curr_uuid: str = ""  # runtime field, set by API/Celery
    # A9 (BH-044): shared directory where the worker stages segment mmCIFs
    # as run-independent URLs (/files/adhoc/<sha256>.cif) for RCSB
    # structure search. Celery-dispatched runs are NOT in the API registry,
    # so /files/{uuid}/... 404s for them. Empty = legacy uuid URL fallback.
    adhoc_files_dir: str = ""
    # SSH upload configuration (for local/validation runs)
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_key: str = ""
    ssh_remote_path: str = ""
    ssh_public_url: str = ""
    # F-24 (2026-10-05, audit): additive RCSB mixed-complex query. When True,
    # structure similarity additionally queries the "Protein/NA" entity class
    # and APPENDS unique hits to the base ("Protein (only)"/"Nucleic acid
    # (only)") results. Base query untouched; @10 windows immutable; flag
    # default OFF => byte-identical legacy behavior (additive-invariant).
    rcsb_include_mixed_complexes: bool = False

@dataclass
class FoldseekConfig:
    foldseek_exec: str = "foldseek"
    # Local-mode database prefix as created by
    # `foldseek databases Alphafold/Swiss-Prot <prefix>` (v3.138: populated on
    # the cluster PVC by a one-shot bootstrap Job). Missing/empty disables
    # local mode; the resolver then falls back to remote (see `mode`).
    db_path: str = "/app/databases/foldseek/swissprot"
    # Local PDB database (supplementary foldseek_pdb; local only).
    pdb_db_path: str = "/app/databases/foldseek/pdb"
    # "local" (subprocess vs db_path, falls back to remote on local failure),
    # "remote" (public foldseek REST only), "off" (resolver disabled).
    mode: str = "local"
    # Remote-mode REST parameters (public foldseek server, 3Di/AA mode).
    remote_url: str = "https://search.foldseek.com/api"
    remote_database: str = "afdb-swissprot"
    remote_polls: int = 12
    remote_poll_interval_s: float = 5.0
    remote_timeout_s: float = 10.0
    # Caps for both modes.
    max_target_hits: int = 20
    search_timeout_s: int = 300
    # Local search: 1 = ungapped prefilter (scans every target; seconds on
    # Swiss-Prot), 0 = foldseek's k-mer default, which without a precomputed
    # index rebuilds one per query (~450 s on 2 CPUs: every run timed out and
    # went to the public server, 2026-11-17). Same top hits on the test set.
    prefilter_mode: int = 1
    # Two runs share a UI worker pod's 4 CPUs.
    threads: int = 2


@dataclass
class IdentifiersCacheConfig:
    directory: str = "/app/runs"
    file: str = "resolver_cache.sqlite3"


@dataclass
class NamesConfig:
    ccd_db: str = "databases/ccd.json"
    maps_db: str = "databases/maps.json"
    manual_db: str = "databases/manual.json"



@dataclass
class VerificationConfig:
    verify_top_n: int = 100
    # Candidate groups that only supplementary sources produced are verified
    # AFTER the regular verify_top_n window, at most this many per segment.
    verify_top_n_supplementary: int = 20
    similarity_top_n: int = 10
    enable_annotation_quality: bool = True
    # v3.142 (1c): bounded live-API enrichment for annotation signals the
    # local mirrors structurally lack (PUG IUPAC/synonyms). ON by default
    # (user ruling 2026-10-22); every live call counts against a per-segment
    # budget and uses a short timeout; failure falls back silently to the
    # mirror schema (NCBI ban history 2026-09-25 is why mirrors exist).
    annotation_live_fetch: bool = True
    annotation_live_budget_per_segment: int = 25
    annotation_fetch_timeout_s: float = 3.0
    # Item-4 correction (user ruling 11-03): per-process PUG rate limit in
    # seconds between live annotation calls (<=1 req/s/pod default). The
    # fleet-scale NCBI throttling (503 PUGREST ServerBusy) scales with
    # aggregate request rate; the pod-local limiter plus 503/429 retry
    # with Retry-After backoff (throttled attempts don't consume the
    # per-segment budget) keeps live fetch viable at fleet size.
    annotation_live_min_interval_s: float = 1.0
    resolver_weight: float = 0.4
    similarity_weight: float = 0.4
    annotation_weight: float = 0.2
    # Red-team batch-4 (D-08, F-track): belief already counts evidence
    # FAMILIES; this flag additionally normalizes by the number of sources
    # that could have reported the ident type's class (B = 100*n_seen/n_possible).
    # OFF by default pending the G-A evaluation of its calibration impact.
    belief_source_normalize: bool = False
    tm_score_threshold: float = 0.5
    min_final_confidence: float = 0.0
    # F14: skeleton-aware rerank of chemical candidates before the verify_top_n
    # window cut. Above this many chemical candidates in a segment, rerank is
    # skipped (legacy consensus order kept) to bound worst-case cost.
    verify_rerank_max_candidates: int = 25000
    # D-10 (batch-4): the rerank resolves candidates through the local
    # mirror ONLY (zero network); a hard wall cap plus a fraction of the
    # remaining stage budget bound its cost.
    verify_rerank_wall_cap_s: float = 30.0
    verify_rerank_budget_fraction: float = 0.2



ConfigSection = Union[
    LoaderConfig,
    ExecutorConfig,
    TaskTimeoutConfig,
    SignaturesConfig,
    IdentifiersConfig,
    IdentifiersCacheConfig,
    BlastConfig,
    ChemblConfig,
    IdsmConfig,
    PubchemConfig,
    AlphafindConfig,
    PDBConfig,
    FoldseekConfig,
    NamesConfig,
    VerificationConfig,
]


@dataclass
class RunConfig:
    """Run-level configuration combining all sections."""
    loader: LoaderConfig = field(default_factory=LoaderConfig)
    executor: ExecutorConfig = field(default_factory=ExecutorConfig)
    timeouts: TaskTimeoutConfig = field(default_factory=TaskTimeoutConfig)
    signatures: SignaturesConfig = field(default_factory=SignaturesConfig)
    identifiers: IdentifiersConfig = field(default_factory=IdentifiersConfig)
    identifiers_cache: IdentifiersCacheConfig = field(default_factory=IdentifiersCacheConfig)
    blast: BlastConfig = field(default_factory=BlastConfig)
    chembl: ChemblConfig = field(default_factory=ChemblConfig)
    idsm: IdsmConfig = field(default_factory=IdsmConfig)
    pubchem: PubchemConfig = field(default_factory=PubchemConfig)
    alphafind: AlphafindConfig = field(default_factory=AlphafindConfig)
    pdb: PDBConfig = field(default_factory=PDBConfig)
    foldseek: FoldseekConfig = field(default_factory=FoldseekConfig)
    names: NamesConfig = field(default_factory=NamesConfig)
    verification: VerificationConfig = field(default_factory=VerificationConfig)

    # raw overrides map (for runtime edits from web UI)
    _overrides: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_configparser(cls, cp: configparser.ConfigParser) -> RunConfig:
        """Build from a ConfigParser instance."""
        config = cls()

        # Mapping of section names to config attributes and their dataclasses
        section_mapping = {
            "loader": ("loader", LoaderConfig),
            "tasks": ("executor", ExecutorConfig),
            "timeouts": ("timeouts", TaskTimeoutConfig),
            "signatures": ("signatures", SignaturesConfig),
            "identifiers": ("identifiers", IdentifiersConfig),
            "identifiers_cache": ("identifiers_cache", IdentifiersCacheConfig),
            "blast": ("blast", BlastConfig),
            "chembl": ("chembl", ChemblConfig),
            "idsm": ("idsm", IdsmConfig),
            "pubchem": ("pubchem", PubchemConfig),
            "ALPHAFIND": ("alphafind", AlphafindConfig),
            "alphafind": ("alphafind", AlphafindConfig),
            "PDB": ("pdb", PDBConfig),
            "pdb": ("pdb", PDBConfig),  # lowercase variant
            "foldseek": ("foldseek", FoldseekConfig),
            "names": ("names", NamesConfig),
        
            "verification": ("verification", VerificationConfig),
        }

        for section_name, (attr_name, dataclass_type) in section_mapping.items():
            if cp.has_section(section_name):
                section_config = getattr(config, attr_name)
                # Get type hints for proper type resolution
                type_hints = get_type_hints(dataclass_type)
                for field_name in dataclass_type.__dataclass_fields__:
                    if cp.has_option(section_name, field_name):
                        field_type = type_hints.get(field_name, str)
                        value = cls._get_config_value(cp, section_name, field_name, field_type)
                        setattr(section_config, field_name, value)

        # Handle miscellaneous section for uid_length, temporary_directory, use_temporary_directory
        if cp.has_section("miscellaneous"):
            if cp.has_option("miscellaneous", "uid_length"):
                config._overrides["miscellaneous.uid_length"] = cp.getint("miscellaneous", "uid_length")
            if cp.has_option("miscellaneous", "temporary_directory"):
                config._overrides["miscellaneous.temporary_directory"] = cp.get("miscellaneous", "temporary_directory")
            if cp.has_option("miscellaneous", "use_temporary_directory"):
                config._overrides["miscellaneous.use_temporary_directory"] = cp.getboolean("miscellaneous", "use_temporary_directory")

        _apply_deployment_env_overrides(config)
        return config

    @staticmethod
    def _get_config_value(cp: configparser.ConfigParser, section: str, option: str, field_type: type) -> Any:
        """Get a config value with proper type conversion."""
        # Handle basic types
        if field_type is bool:
            return cp.getboolean(section, option)
        elif field_type is int:
            return cp.getint(section, option)
        elif field_type is float:
            return cp.getfloat(section, option)
        elif field_type is str:
            return cp.get(section, option)
        else:
            # Default to string for unknown types
            return cp.get(section, option)

    @classmethod
    def from_ini_path(cls, path: Union[str, Path]) -> RunConfig:
        """Load from an INI file path."""
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")
        
        cp = configparser.ConfigParser()
        cp.read(path)
        return cls.from_configparser(cp)

    @classmethod
    def from_default_ini(cls) -> RunConfig:
        """Load from the repo root config.ini. Falls back to RunConfig() if not found."""
        # Find config.ini relative to this file's location (repo root)
        repo_root = Path(__file__).resolve().parents[2]
        config_path = repo_root / "config.ini"
        
        if not config_path.exists():
            config = cls()
            _apply_deployment_env_overrides(config)
            return config
        
        cp = configparser.ConfigParser()
        cp.read(config_path)
        return cls.from_configparser(cp)

    def override(self, path: str, value: Any) -> None:
        """Override a single value by dot-path, e.g. 'loader.guess_missing_elements' = False."""
        parts = path.split(".")
        if len(parts) != 2:
            raise ValueError(f"Invalid override path: {path}. Expected format: 'section.field'")
        
        section_name, field_name = parts
        
        # Get the section object
        if not hasattr(self, section_name):
            raise ValueError(f"Unknown config section: {section_name}")
        
        section_obj = getattr(self, section_name)
        
        # Check if field exists in the section
        if not hasattr(section_obj, field_name):
            raise ValueError(f"Unknown config field: {field_name} in section {section_name}")
        
        # Store the override
        self._overrides[path] = value
        
        # Apply the override
        setattr(section_obj, field_name, value)

    def save_overrides(self, path: Union[str, Path]) -> None:
        """Save runtime overrides to a JSON file."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            json.dump(self._overrides, f, indent=2)

    @classmethod
    def load_overrides(cls, path: Union[str, Path]) -> dict[str, Any]:
        """Load runtime overrides from a JSON file."""
        path = Path(path)
        if not path.exists():
            return {}
        with open(path, "r") as f:
            return json.load(f)

    def apply_overrides(self, overrides: dict[str, Any]) -> None:
        """Apply a dictionary of overrides with flat dot-path keys."""
        for path, value in overrides.items():
            self.override(path, value)

    def apply_nested_overrides(self, nested: dict[str, Any]) -> None:
        """Apply a nested dictionary of overrides, walking dicts and building dot-paths.
        
        Traverses nested dicts and calls self.override(path, value) for each leaf,
        building dot-paths like "signatures.smiles". Skips keys starting with "_".
        """
        def walk(obj: Any, prefix: str = "") -> None:
            if not isinstance(obj, dict):
                return
            for key, value in obj.items():
                if key.startswith("_"):
                    continue
                path = f"{prefix}.{key}" if prefix else key
                if isinstance(value, dict):
                    walk(value, path)
                else:
                    self.override(path, value)
        
        walk(nested)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RunConfig:
        """Reconstruct RunConfig from a dictionary (e.g., from JSON).
        
        Args:
            d: Dictionary with config structure from to_dict().
            
        Returns:
            New RunConfig instance with values from the dictionary.
        """
        config = cls()
        for section_name, section_data in d.items():
            if section_name.startswith("_"):
                continue
            if not hasattr(config, section_name):
                continue
            section_obj = getattr(config, section_name)
            if hasattr(section_obj, "__dataclass_fields__"):
                for field_name, field_value in section_data.items():
                    if hasattr(section_obj, field_name):
                        setattr(section_obj, field_name, field_value)
        return config

    def to_dict(self) -> dict[str, Any]:
        """Convert config to a JSON-serializable dictionary."""
        result = {}
        for field_name in self.__dataclass_fields__:
            if field_name.startswith("_"):
                continue
            field_value = getattr(self, field_name)
            if hasattr(field_value, "__dataclass_fields__"):
                result[field_name] = asdict(field_value)
            else:
                result[field_name] = field_value
        return result

    def to_ini_path(self, path: Union[str, Path]) -> None:
        """Write the current config state to an INI file."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        
        cp = configparser.ConfigParser()
        
        section_mapping = {
            "loader": "loader",
            "executor": "tasks",
            "timeouts": "timeouts",
            "signatures": "signatures",
            "identifiers": "identifiers",
            "identifiers_cache": "identifiers_cache",
            "blast": "blast",
            "chembl": "chembl",
            "idsm": "idsm",
            "pubchem": "pubchem",
            "alphafind": "ALPHAFIND",
            "pdb": "PDB",
            "foldseek": "foldseek",
            "names": "names",
            "verification": "verification",
        }
        
        for attr_name, section_name in section_mapping.items():
            if not hasattr(self, attr_name):
                continue
            
            section_obj = getattr(self, attr_name)
            if not hasattr(section_obj, "__dataclass_fields__"):
                continue
            
            cp.add_section(section_name)
            
            for field_name in section_obj.__dataclass_fields__:
                value = getattr(section_obj, field_name)
                if isinstance(value, bool):
                    value = "yes" if value else "no"
                cp.set(section_name, field_name, str(value))
        
        with open(path, "w") as f:
            cp.write(f)


def load_config_from_path(path: Union[str, Path]) -> RunConfig:
    """Load configuration from an INI file path."""
    return RunConfig.from_ini_path(path)


def merge_with_dict(config: RunConfig, overrides: dict[str, Any]) -> RunConfig:
    """Merge a dictionary of overrides into the config."""
    config.apply_overrides(overrides)
    return config


# API configuration constants (for validation API compatibility)
# F-06: no credentials / resolvable cluster service name in repo defaults.
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://validation@localhost:5432/bat3_validation"
)

CELERY_BROKER_URL = os.getenv(
    "CELERY_BROKER_URL",
    "redis://bat3-redis.ceitec-biodata-ns.svc.cluster.local:6379/0"
)

MDDBR_API_BASE = os.getenv(
    "MDDBR_API_BASE",
    "https://mdposit.mddbr.eu/api/rest/v1"
)

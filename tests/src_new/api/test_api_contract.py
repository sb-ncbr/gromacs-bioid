"""Additive-only schema contract guard for the public API response models.

The UI's /runs/:id page depends on an additive-only contract — fields may be ADDED but never
renamed, removed, or retyped. This test enforces it mechanically:

  - BASELINE: the exact field set of each response model when the contract
    was introduced.
  - REGISTERED_ADDITIONS: fields added later, keyed by the feature that
    added them. A model may only carry fields from BASELINE plus fields
    registered here — any unregistered change FAILS this test, forcing
    the author to consciously register additions (and their motivation).

Registered additions so far:
  - run_name: run_name on RunSummaryResponse.
"""

from __future__ import annotations

from src_new.api.models import (
    MoleculeInstanceInfo,
    MoleculeSummaryResponse,
    RenderPathsResponse,
    RenderSegmentSelector,
    RunStatusResponse,
    RunSummaryResponse,
    VerifiedHitItem,
)

BASELINE: dict[str, set[str]] = {
    "RunSummaryResponse": {
        "error_count", "finished_at", "input_kind", "pipeline_name",
        "run_id", "started_at", "status", "task_count", "warning_count",
    },
    "MoleculeSummaryResponse": {
        "run_id", "segment_meta", "segments", "total_fragment_count",
        "type_counts", "unique_molecules",
    },
    "RunStatusResponse": {
        "critical_errors", "events", "pipeline", "run_id", "tasks",
        "updated_at", "warnings",
    },
    "VerifiedHitItem": {
        "annotation_quality_score", "belief", "database", "database_url",
        "equivalence_class_id", "final_confidence", "ground_truth_override",
        "ident_type", "identifier", "is_verified", "rejection_reason",
        "resolver_score", "segment", "similarity_score", "skeleton_sim",
        "supporting_evidence_count",
    },
    "MoleculeInstanceInfo": {
        "segment_ids", "molecule_type", "atom_count", "residue_count",
        "smiles",
    },
    "RenderPathsResponse": {
        "geometry", "run_id", "segment_pngs", "segments", "system_mmcif",
        "system_png", "total_atom_count",
    },
    # Added wholesale with the nested selector model; its fields are their
    # own baseline from the moment the model exists.
    "RenderSegmentSelector": {
        "chains", "atom_index_ranges", "atom_count",
    },
}

# feature -> {model: fields added by that feature}
REGISTERED_ADDITIONS: dict[str, dict[str, set[str]]] = {
    "run_name": {"RunSummaryResponse": {"run_name"}},
    "segment_progress": {"RunStatusResponse": {"progress"}},
    "hit_name_organism": {"VerifiedHitItem": {"name", "organism"}},
    "unique_segment_names": {"MoleculeInstanceInfo": {"segment_names"}},
    "render_selectors": {"RenderPathsResponse": {"segment_selectors"}},
    # all copies as compact auth_seq_id ranges (whole-molecule colouring)
    "residue_ranges": {"RenderSegmentSelector": {"residue_ranges"}},
    # expiry on the results page; the owner can keep a run longer
    "run_retention": {"RunSummaryResponse": {"retention"}, "RunStatusResponse": {"retention"}},
    # incomplete runs, queues, automatic retries, rerun links
    "run_incomplete": {"RunSummaryResponse": {"incomplete_count", "rerun_of", "superseded_by"},
                       "RunStatusResponse": {"incomplete", "rerun_of", "superseded_by"}},
    "run_queues": {"RunSummaryResponse": {"queue"}, "RunStatusResponse": {"queue"}},
    "automatic_retries": {"RunSummaryResponse": {"attempt"}, "RunStatusResponse": {"retry", "attempts"}},
    # partial runs (status stays success)
    "run_completeness": {"RunSummaryResponse": {"completeness", "partial_stages"}},
    # runs re-queued under the same id when their worker restarted
    "worker_restarts": {"RunStatusResponse": {"restarts"}},
    # the settings a run used, shown on the results page
    "run_config": {"RunStatusResponse": {"preset", "config"}},
}

_MODELS = {
    "RunSummaryResponse": RunSummaryResponse,
    "MoleculeSummaryResponse": MoleculeSummaryResponse,
    "RunStatusResponse": RunStatusResponse,
    "VerifiedHitItem": VerifiedHitItem,
    "MoleculeInstanceInfo": MoleculeInstanceInfo,
    "RenderPathsResponse": RenderPathsResponse,
    "RenderSegmentSelector": RenderSegmentSelector,
}


def _registered_fields(model_name: str) -> set[str]:
    merged: set[str] = set()
    for items in REGISTERED_ADDITIONS.values():
        merged |= items.get(model_name, set())
    return merged


class TestAdditiveContract:
    def test_no_field_removals(self) -> None:
        """Every baseline field must still exist in the model."""
        for name, model in _MODELS.items():
            current = set(model.model_fields)
            missing = BASELINE[name] - current
            assert not missing, (
                f"{name}: fields removed (violates additive-only "
                f"contract): {sorted(missing)}"
            )

    def test_all_additions_registered(self) -> None:
        """New fields must be registered with the gap item that added them."""
        for name, model in _MODELS.items():
            current = set(model.model_fields)
            added = current - BASELINE[name]
            unregistered = added - _registered_fields(name)
            assert not unregistered, (
                f"{name}: unregistered field additions: {sorted(unregistered)} "
                f"— add them to REGISTERED_ADDITIONS with the gap item as key"
            )

    def test_registered_fields_are_new_only(self) -> None:
        """Guard against baseline drift: registered additions must not
        overlap the baseline (a re-registration of an old field hides a
        past contract violation)."""
        for name in _MODELS:
            overlap = _registered_fields(name) & BASELINE[name]
            assert not overlap, (
                f"{name}: registered additions re-list baseline fields: "
                f"{sorted(overlap)}"
            )

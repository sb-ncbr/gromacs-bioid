# scripts/stats

Statistics, audit and analysis tooling used to evaluate BioID on a large corpus
of molecular dynamics deposits (see the "Methodology" page of the
documentation). `MANIFEST.csv` lists the scripts with a one-line class and note.

The scripts expect the layout of the evaluation environment: results under
`/data/validation/<entry>/results.json`, a PostgreSQL database with the
ground-truth tables (`DATABASE_URL` / `VALIDATION_DB_URL`) and, for some of
them, the BioID source tree under `/app`. Most paths can be overridden with
environment variables (for example `VALIDATION_DATA_ROOT`).

## Principles

- Scripts are read-only on results. Outputs go to a scratch directory, never
  over the official artifacts.
- Statistics are reported with absolute counts, percentages and the
  denominator, never as percentages alone.
- A run that has to reproduce published numbers is checked against frozen
  denominators (strict anchor gate) before any output is written.
- Do not regenerate official artifacts without a replay: frozen denominators,
  timestamp normalization in diffs, scratch outputs only.

## Overview

| area | scripts |
|---|---|
| Campaign statistics (S1-S7: coverage, failures, stages, molecules, exact-match and similarity hit@K) | `campaign_stats.py`, `validation_similarity.py`, `offline_hit_k.py`, `gt_rules.py`, `harvest_chemical_gt.py` |
| Package assembly | `assemble_stats_package*.py`, `bag_funnel*.py`, `per_molecule_*.py`, `molecule_export.py` |
| Audits of the hit@K metric | `audit_*.py`, `rank_audit*.py`, `residue_scan.py`, `coverability_probe.py`, `beyond_gt_v14.py`, `probe_beyond_gt.py` |
| Signature-stage (S0) analysis | `sigstage_probe.py` (S0 scoring: ground truth against the signature-stage outputs, before identification and ranking; skeleton fingerprint >= 0.7 for chemistry, alignment identity >= 0.9 for sequences, element channel for ions), `sigstage_audit.py` (S0 against S7 per annotation), `sigstage_casefiles.py`, `sigstage_chemrerank.py`, `sigstage_report.py`, `sigstage_merge.py` (merge shards under a strict anchor gate), `failure_mode_audit.py` (mutually exclusive decomposition of the residual failures) |
| Similarity cache maintenance | `sigstage_heal.py` (measure and repair cached zero similarities that came from failed lookups), `sigstage_warmup.py` (resolve dropped pairs ahead of a rerun), `ghost_curation_list.py` (classify unresolvable ground-truth identifiers) |
| Replay | `replay_identify_verify.py`, `replay_verification.py`, `replay_gate_run.py`, `replay_gate_diff.py`, `strip_for_reidentify.py` |
| Nucleic-acid analysis | `n1_*.py` |

`campaign_stats.py`, `gt_rules.py`, `harvest_chemical_gt.py`,
`strip_for_reidentify.py`, `replay_identify_verify.py` and
`replay_verification.py` also exist in `scripts/`; the copies are kept in
sync. `validation_similarity.py` here re-exports the engine in `scripts/`.

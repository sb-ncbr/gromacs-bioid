# Internal API

The public runs API is documented in [REST API](rest-api.md). This page
covers what is **not** meant for users: the operator routes of the BioID API
and the file-serving contract RCSB structure search depends on.

## BioID API — operator routes

`uvicorn src_new.api.main:app`. The runs
router is mounted twice, at `/runs` and `/api/v1/runs`; the BioID ingress
only routes `/api`, `/files`, `/health`, `/docs` and `/openapi.json` to it, so
the unprefixed routes below are reachable only inside the cluster.

| Route | Purpose |
|---|---|
| `GET /runs/config/default` | the server's full run configuration (deployment fields included) |
| `GET /runs/config/parallel-default` | the same with the `*_parallel` flags on; such a config is rejected by `POST /runs` |
| `POST /runs/rerun-all` | re-queues every run in the runs directory (also mounted under `/api/v1/runs`, so publicly reachable) |
| `GET /health/live`, `/health/ready` | Kubernetes probes (only this app has them) |
| `GET /files/adhoc/{name}` | temporary query structures for RCSB (below) |
| `GET /files/validation-<eid>-<ts>/input/<name>` | batch-run input files for RCSB (below) |

The API also runs the zombie-run reaper (a running run whose heartbeat is
older than 3 min lost its worker: retried at once where the queue's automatic
retries allow it, else failed; `BAT3_RUN_REAPER=0` disables,
`BAT3_RUN_REAPER_INTERVAL_S` default 300 for the full sweep,
`BAT3_RUN_REAPER_FAST_INTERVAL_S` default 60 for the stale-heartbeat check)
under a Redis leader lock. Workers shutting down (SIGTERM) re-queue their
running runs themselves under the same run id.

## The RCSB file-serving contract

RCSB structure search fetches the query structure from a public URL, so the
deployment must serve the files its workers search with:

- Resolvers publish URLs of the form `<deployment_file_url>/files/...`.
  `DEPLOYMENT_FILE_URL` (set on all workers to
  `https://bioid.cerit-sc.cz`) overrides `[pdb]
  deployment_file_url`.
- Query structures are staged in `BAT3_ADHOC_DIR` (`/app/runs/_adhoc`) and
  served by `/files/adhoc/<name>`; files are kept `BAT3_ADHOC_RETENTION_DAYS`
  (7) days. This does not depend on the run registry.
- Batch runs (`run_id = validation-<eid>-<timestamp>`) map to
  `/data/validation/<eid>/input/<name>` with strict guards (numeric eid,
  `input/` prefix, no traversal, no listings; anything else 404).
- A wrong `deployment_file_url` makes RCSB answer "received a 404 from the
  underlying service", and the structure-search channel silently returns
  nothing. Runs record such losses under
  `identification/structure_search_unavailable`.
- Fallback when deployment serving is off (`use_deployment_file_access =
  no`): upload by SSH/SCP to a static host (`[PDB_UPLOAD_*]` sections).

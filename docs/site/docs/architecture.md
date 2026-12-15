# Architecture

Components of a BioID deployment on Kubernetes (namespace `<namespace>`,
images from `<registry>`). One backend image, `<registry>/bat3-validation-api`
(built from `Dockerfile.full`; the repository is copied to `/app`), serves
every backend role; the role is chosen by the container command.

```text
 bioid.cerit-sc.cz
 ---------------------------------
  /              -> bat3-ceitec-bat3-web  (ui/, nginx)
  /api /files /health /docs /openapi.json
                 -> bat3-ceitec-bat3-api  (src_new FastAPI)
  /mcp           -> bioid-mcp             (mcp_server/)
  /documentation -> validation-docs       (this site)

  bioid-mcp --HTTP--> bat3-ceitec-bat3-api --Celery--> bat3-redis (broker + results)
                                                          |
                     queue validation.ui.celery           |  queue celery
                 +----------------------------------------+-------------------------+
                 v                                                                  v
         bat3-ui-worker  (web/API/MCP runs)                    bat3-ceitec-bat3-worker (batch runs)
                 \                                                                  /
                  +--> src_new pipeline: load -> segment -> signatures -> identify --+
                       (2 passes) -> verify -> export -> render
                                   |
     volumes: /app/databases (BLAST, Foldseek, PubChem/ChEMBL mirrors, indexes)
              /app/runs (web/API runs)   /data/validation (batch-run entries)
     external: RCSB, AlphaFind, PubChem, ChEMBL, IDSM, LIPID MAPS, GlyCosmos
```

## Deployments

| Deployment | Runs | Job |
|---|---|---|
| `bat3-ceitec-bat3-api` | `uvicorn src_new.api.main:app --workers 4` (command pinned in the deployment) | public runs API, `/files` serving, run reaper |
| `bat3-ui-worker` | `celery -A src_new.celery_app worker --pool=threads --concurrency=2 -Q validation.ui.celery` | executes every run submitted through the web application, the REST API or the MCP server (`VALIDATION_UI_QUEUE` on the API routes them here) |
| `bat3-ceitec-bat3-worker` | `celery -A src_new.celery_app worker --pool=threads --concurrency=2 --prefetch-multiplier=1` (default queue `celery`) | batch runs (directly dispatched), re-runs |
| `bat3-ceitec-bat3-web` | `bat3-frontend` image (`Dockerfile.frontend`: `ui/` built with Vite, served by nginx) | the web application; proxies `/api` and `/files` to the API |
| `bioid-mcp` | `bioid-mcp` image (`Dockerfile.mcp`, `python -m mcp_server`) | MCP server, a client of the public API |
| `validation-docs` | `bat3-docs` image (`Dockerfile.docs`) | this site, at `/documentation/` |
| `bat3-redis` | `redis:8-alpine` | Celery broker and result backend |

Replica counts change with load; the workers' resource limits are 4 CPU and
20 GiB (fleet) or 10 GiB (UI workers).

Kubernetes manifests are in `deploy/` (`ui-worker.yaml`, `mcp-server.yaml`,
`validation-docs.yaml`, `bioid-ingress-extras.yaml` for the `/mcp` and
`/documentation` paths, nginx configs, `release.sh`) and `k8s/` (the database
build Jobs). Live deployments can drift from the manifests (images and
environment set with `kubectl set`); compare with the live object before
applying a manifest.

## Storage

| Volume | Mounted at | Holds |
|---|---|---|
| databases PVC | `/app/databases` | BLAST databases (nr, nt, core_nt, pdbaa, pdbnt, Swiss-Prot, UniRef50), Foldseek databases, PubChem and ChEMBL SQLite mirrors, SIFTS/SwissLipids/ChEBI indexes |
| runs PVC | `/app/runs` | one directory per web/API run: `input/`, `config.ini`, `results.json`, logs, `render/`; `_adhoc/` for RCSB query files |
| validation PVC (NFS) | `/data/validation` | batch-run entries `<eid>/input/`, `<eid>/results*.json`, batch configs, statistics artifacts, backups |
| pod-local | `/app/cache` | resolver cache (`BAT3_IDENTIFIERS_CACHE_DIR`; SQLite WAL does not work on NFS) |

## Life of a run

1. `POST /api/v1/runs` validates the upload and settings, writes
   `runs/<id>/input/`, `config.ini` and a `queued` `results.json`, and sends
   `run_pipeline_task` to `validation.ui.celery`.
2. A UI worker takes a per-run Redis lock and runs the pipeline in a child
   process with a wall-clock limit. Stages run serially; each expensive stage
   has a budget.
3. Progress and results are written **only** to `results.json`
   (`ResultsManager`, atomic writes). Celery task state is not a completion
   signal.
4. The API reads `results.json` for every response; the reaper marks runs
   failed whose task disappeared (worker killed).

Batch runs follow the same steps on the fleet worker, with inputs and
results under `/data/validation/<eid>/` (see
[Running validations](running-a-validation.md)).

## Invariants

- **One image per batch**: during a batch or re-run, every worker that executes
  pipeline code runs the same image. Mixed-image fleets corrupt comparisons.
- **Results are the truth**: never mark completion from queue or Celery state
  alone.
- **No silent channels**: every generator or database failure must reach
  `results.json` `stage_errors`, not just the log.
- **Workers that run BLAST keep `BLASTDB_MEM_MAP=0`**: BLAST then reads the
  NFS volume with `read()`; a memory-mapped page on a stalled NFS mount kills
  the process with SIGBUS.

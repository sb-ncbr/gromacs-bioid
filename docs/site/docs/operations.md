# Operations

Running the BioID service on the CEITEC cluster (namespace
`ceitec-biodata-ns`). Component layout: [Architecture](architecture.md).

## Addresses

BioID's official address is `https://bioid.cerit-sc.cz`. `bioid.ceitec.cz`
serves the same site, and the original
`bioid-ceitec.dyn.cloud.e-infra.cz` keeps working for links shared before
December 2026. The two new names run on CERIT's current load balancer (Ingress
class `nginx-traefik`, `deploy/bioid-ceitec-cz-ingress.yaml`); alert e-mail is
still sent from the original name, as CERIT allows no e-mail from a name on
that load balancer.

## Images

| Image | Built from | Deployed to |
|---|---|---|
| `cerit.io/tomsko/bat3-validation-api` | `docker build -f Dockerfile.full .` (includes BLAST, Foldseek, PyMOL, RDKit) | `bat3-ceitec-bat3-api`, `bat3-ceitec-bat3-worker`, `bat3-ui-worker` |
| `cerit.io/tomsko/bat3-frontend` | `docker build -f Dockerfile.frontend .` (`ui/`) | `bat3-ceitec-bat3-web` |
| `cerit.io/tomsko/bioid-mcp` | `docker build -f Dockerfile.mcp .` | `bioid-mcp` |
| `cerit.io/tomsko/bat3-docs` | `docker build -f Dockerfile.docs docs/site` (`mkdocs build --strict`) | `validation-docs` |

Build from a clean checkout of the commit you release (a detached worktree),
never from a working tree with local changes. Use a new tag for every build:
`kubectl set image` to an identical string is a no-op, and nodes may serve a
cached image for a re-pushed tag. Prefer digest references
(`image@sha256:…`) for the backend.

## Rollout

The backend release sets **one** backend image on the API, the fleet worker
and the UI worker (and optionally a new frontend tag), in one step:

1. **Refuse if busy**: every Celery queue (`celery`, `validation.ui.celery`,
   and any campaign queue) must be empty and no task active (a rollout
   kills running pipelines).
2. **Snapshot** each deployment's YAML before changing it.
3. `kubectl set image` on `bat3-ceitec-bat3-worker` (containers `worker` and
   `cache-seed`), `bat3-ui-worker`, `bat3-ceitec-bat3-api`, and set
   `BAT3_CODE_VERSION=git-<short sha>` on each; frontend:
   `set image deploy/bat3-ceitec-bat3-web web=…`.
4. Wait for `kubectl rollout status` on all of them.
5. **Verify**: each pod's `imageID` digest, the served `index-*.js` hash of
   the web application, and `code_version` in
   `GET https://bioid.cerit-sc.cz/api/v1/capabilities`.

All of this is `deploy/release.sh` (since 2026-11-17 in the repository):

```
deploy/release.sh --backend sha256:<digest> --code <short sha> \
                  [--web <frontend tag>] [--docs <docs tag>] [--mcp <mcp tag>]
```

Any combination; web, docs and MCP alone need no empty queue. It retries
flaky registry lookups, asks a live worker for active runs, writes snapshots
to `~/bioid-release-snapshots` (outside the repository: the specs carry
environment values; roll back with `kubectl apply -f <snapshot>`), and warns
afterwards if secret environment, the alarm address or the shared cache URL
went missing, or the old config overlay is still mounted.

Production manifests live in `deploy/live/` (`deploy/export-live.sh`
exports them and refuses while any carries a literal secret). The Helm chart
`bat3-chart/` is retired: Helm last deployed BioID on 2026-09-10 and an
upgrade would roll production back two months, so the chart now refuses to
render (`bat3-chart/RETIRED.md`). Other objects: `deploy/mcp-server.yaml`,
`deploy/bioid-cache-redis.yaml`, and the docs and MCP paths on the BioID host
(`/documentation`, `/mcp`) as separate Ingresses in
`deploy/bioid-ingress-extras.yaml`.

Never mix images across worker classes during a campaign or re-run wave
(era unity). The dark-matter worker (`bat3-darkmatter-worker`) belongs to a
separate study and is not touched by a BioID release.

### Before every backend release

Run `deploy/smoke-worker.sh cerit.io/tomsko/bat3-validation-api:<tag>`: it
starts a Celery worker from the image against a throwaway Redis and fails
unless the worker reaches "ready". Unit tests do not catch dependency drift
in the image (2026-11-10: a rebuild pulled kombu 5.7, which refuses
redis-py 5.0; every worker crash-looped and the release was rolled back).

## Admin page

`https://bioid.cerit-sc.cz/admin` is the operations
dashboard: queues (pause, resume, purge), Celery workers and their runs,
BioID deployments and pods (scale, restart, logs), runs (cancel, delete to
trash, change retention), retention status and trash (restore), storage,
limits. Backend: `src_new/api/admin.py` (`/api/v1/admin/*`, not in the public
schema). It only touches BioID's own deployments (`DEPLOYMENTS` there); the
namespace also runs other teams' workloads and the validation stack.

The password is `BAT3_ADMIN_PASSWORD` on the API deployment, from the secret
`bioid-api-secrets` (unset = admin disabled). Sign-ins are limited to 10
failures per address per 15 minutes and 100 per hour overall; sessions last
12 hours and end when the password changes.

### Submission limits

Edited on the admin page (*Submission limits*): runs per address per hour,
the queue cap (0 = no limit) and per-address or CIDR exceptions with their own
hourly limit. Stored in `<runs>/_settings/limits.json` (survives restarts;
Redis does not persist), in force within 10 s; `BAT3_SUBMIT_LIMIT_PER_HOUR` and
`BAT3_QUEUE_CAP` are only the defaults. In-cluster clients call the API
service directly and are seen with their pod address (10.42.0.0/16).

### NCBI

Verification fetches nr/nt sequences from NCBI E-utilities. NCBI allows 3
requests/s per caller, 10/s with an API key, counted across the whole fleet:
the workers share one budget through the Celery Redis. The key is
`NCBI_API_KEY` in the secret `bioid-api-secrets`, attached to both worker
deployments (`kubectl set env deploy/bat3-ui-worker -c ui-worker
--from=secret/bioid-api-secrets --keys=NCBI_API_KEY`, same for
`bat3-ceitec-bat3-worker -c worker`); re-attach after a helm upgrade.

## Traffic statistics

`src_new/api/traffic.py`; shown on the admin page (*Traffic*). Page views come
from a beacon in the web app (`ui/src/lib/pageviews.ts`) and the docs
(`docs/site/docs/js/stats.js`); API calls from a middleware (routine status
polling is skipped, errors are always recorded). Clients identify themselves
with `X-BioID-Client` (web, mcp, docs). Events are appended to
`<runs>/_traffic/events/<day>/<host>-<pid>.jsonl` (not served, not touched by
run retention) and deleted after 90 days (`BAT3_TRAFFIC_RAW_DAYS`). No address
is stored: the keyed hash and a city-level location from the DB-IP Lite
database at `/app/databases/geoip/dbip-city-lite.mmdb`, downloaded and
refreshed monthly by the API (`BAT3_GEOIP_REFRESH=0` disables;
`BAT3_TRAFFIC=0` turns recording off).

## Run retention

`src_new/api/retention.py`, run hourly by the API's reaper (one leader pod).
A finished run expires 30 days (`BAT3_RETENTION_DAYS`) after it finished, or
after its own `retention` (days, or `preserve` = never). Runs from before the
policy expire 30 days after 2026-11-10 at the earliest. Never expired: the
examples (`BAT3_EXAMPLE_RUNS` and whatever `/runs/examples` serves),
preserved runs, unfinished runs, runs written in the last hour, anything not a
plain run directory.

- **Report-only until `BAT3_RETENTION_ENFORCE=1`** is set on the API: the
  sweep only records what would expire (admin page, *Retention*).
- Expired runs are moved to `<runs>/_expired/` and purged after
  `BAT3_RETENTION_GRACE_DAYS` (7); the admin page restores them (restored runs
  are preserved).
- At most 50 runs (`BAT3_RETENTION_MAX_PER_SWEEP`) are expired per hourly
  sweep, oldest due first; the rest wait for the next sweeps.
- If runs on the *default* retention alone are due for more than half of all
  runs (a wrong `BAT3_RETENTION_DAYS`, a clock jump), the sweep expires nothing
  and logs an error. Runs with their own short retention (a campaign's
  `retention=1`) do not count against this.

## Shared resolver cache

Each worker pod caches resolver answers in its own SQLite file. A second,
shared layer lets a molecule identified on one pod be instant on every
other: a cache-only Redis (`deploy/bioid-cache-redis.yaml`, 768 MB,
least-recently-used eviction, no persistence), separate from the Celery
broker. Workers use it when `BAT3_SHARED_CACHE_URL` is set
(`redis://bioid-cache-redis:6379/0`); unset it to switch the layer off.

Entries are keyed by resolver, mode, the signature and a fingerprint of the
settings that shape answers (thresholds, database paths, search modes), so
runs with different settings never share answers; they expire after 30
days. Only non-empty answers without an error are stored, with their hit
details (the deferred nr/nt skip needs them). If the Redis is unreachable a
worker stops asking it for a minute and resolves as before.

## Nightly known-answers check and alarms

Some failures never raise an error: a missing client library, a service
changing its API, a database gone from the volume. Runs still finish, with
fewer hits. The nightly check catches them.

- **Cases**: on the admin page (*Checks*), add a successful run whose answers
  are known to be right. Its current answer per molecule (database,
  identifier, state) and the databases that answered are recorded, and the
  run is kept permanently. Reported identifications (*Reports*) are good
  candidates once corrected.
- **Every night at 01:30 (Europe/Prague)** the API reruns each case through the
  normal rerun path and compares: a changed identity or a failed run is
  **red**; a database that stopped answering is **amber**, and **red** when the
  same database is missing two nights running; a rerun that does not finish
  in 4 hours is amber. *Run check now* starts one at once.
- Green check runs are deleted; others are kept 7 days for inspection. When
  an answer changed for a good reason (a better match), *Accept* makes the
  observed answer the new known answer.
- **Alarms** go by email to `BAT3_ALERT_EMAIL` (API env; unset = logged only)
  through `relay.muni.cz:25` (STARTTLS, no credentials; `BAT3_SMTP_HOST`,
  `BAT3_SMTP_PORT`, `BAT3_ALERT_FROM` override). A red check mails once; a
  deployment with pods in CrashLoopBackOff, ImagePullBackOff or a container
  configuration error mails at most once per 6 hours. *Send test alarm* on
  the admin page checks delivery.

Both run in the API's run-reaper loop (Redis leader lock: one API pod acts).
State: `<runs>/_settings/known_answers.json` (cases) and
`known_answers_state.json` (last check).

## Scaling

UI workers (`bat3-ui-worker`) execute every web, API and MCP run, two at a
time per pod; scale them with the expected interactive load. The fleet
worker (`bat3-ceitec-bat3-worker`) only matters for campaigns: g1 ran on 24
pods (4 vCPU, 20 GiB each, two pipelines per pod). With a large fleet,
restrict which pods consume the `celery` queue so that RCSB structure search
is not overloaded.

## Health checks

- `kubectl -n ceitec-biodata-ns get deploy` — all ready; API and both worker
  classes on the same image.
- `GET /api/v1/capabilities` — answers, with the expected `code_version`.
- Run an example: submit a small PDB file with the `quick` preset and check
  that it reaches `success` with verified hits.
- `stage_errors` and `identification/structure_search_unavailable` in recent
  results — a database channel that dies shows up here first.
- Free space on the runs and databases volumes; runs are not cleaned up
  automatically, the resolver cache has no TTL.
- Log volume of `stage_time_budget` warnings.

## Known failure classes

| Class | Symptom | Cause | Handling |
|---|---|---|---|
| Broker wedge | throughput collapses without restarts | the network keeps dead TCP connections open | socket timeouts, keepalive and health checks in `src_new/celery_app.py`; `visibility_timeout` 6 h |
| Worker OOM | pods killed on large systems | big pipelines × prefetch | `--prefetch-multiplier=1`, `--concurrency=2` |
| Stalls | a stage runs for hours | slow external services, large searches | stage budgets; slow databases deferred to the second pass |
| SIGBUS / lost tasks | a run vanishes mid-stage | memory-mapped BLAST database on a stalled NFS mount | `BLASTDB_MEM_MAP=0`; late acks; the run reaper marks orphaned runs failed |
| Wrong file URL | RCSB evidence missing on every run | `DEPLOYMENT_FILE_URL` not this deployment | fix the env; see [Internal API](api.md#the-rcsb-file-serving-contract) |
| RCSB overload | `structure_search_unavailable` records | too many concurrent structure searches | per-process cap and backoff; fewer fleet consumers |
| Clock skew | Celery ETA warnings, odd mtimes | NFS server clock ahead of the pods | harmless for result handling |

## The queue control plane (dormant)

`validation-api` (repository-root `main.py` + `queue_processor.py`) ran the
v1–v14 campaigns. Its loops, all inside the API process (APScheduler):

| Loop | Cadence | Does |
|---|---|---|
| Dispatch | 15 s | claims `queued` rows (`SELECT … FOR UPDATE SKIP LOCKED`), creates the run record, sends `run_pipeline_task` with run id `validation-<eid>-<timestamp>`; gated by `VALIDATION_DISPATCH_ENABLED=1`, throttled by `VALIDATION_DISPATCH_CONCURRENCY` (code 12, production 4) |
| Settle | 30 s | marks rows completed from Celery state, or from `results.json` itself (all stages finished, file at least 15 min old) |
| Stale sweep | 30 s | re-queues rows `processing` longer than `VALIDATION_STALE_HOURS` (code 24, production 12); after 3 such cycles the row fails permanently |

Dispatch has been off since 2026-10-09 and `validation-worker` is at 0
replicas; `validation-ui` and the Postgres database remain as the record of
those campaigns. Its routes are listed on [Internal API](api.md).

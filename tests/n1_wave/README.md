# Golden-parity gates
- `test_golden_parity.py` — pytest mirror (dev envs with full deps).
- `run_gates.py` — dependency-free in-pod runner (canonical executor):
  `python3 /data/validation/n1_run_gates.py [eid,...]` with N1_FIXTURES /
  N1_GOLDEN / N1_ALLOW_DELTA env; exit 0 = green.
- `allow_delta.json` — allowlist for intended golden deltas
  (only diffs listed here may pass).
Baseline: all 10 fixtures pass against the goldens on unchanged code.

## Running gates (worker pod, overlay pattern)
```
# sync local code to pod overlay, then:
tar cz src src_new tests | kubectl exec -i -n NAMESPACE POD -c worker -- sh -lc 'tar xz -C /tmp/gate_src'
# golden gates (dep-free runner):
PYTHONPATH=/tmp/gate_src python3 /data/validation/n1_run_gates.py
# unit tests (pytest via user-site; pypi reachable):
PYTHONUSERBASE=/tmp/pylibs PYTHONPATH=/tmp/pylibs/lib/python3.11/site-packages:/tmp/gate_src \
  python3 -m pytest tests/src_new -q
```
Overlay note: include legacy `src/` (generators import src.constants) or registry
tests fail on import. BAT3_SRC env on helper scripts forces overlay-first import.

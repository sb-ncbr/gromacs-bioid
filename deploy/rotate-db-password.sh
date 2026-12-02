#!/bin/bash
# Rotate the validation-postgres password (GitHub #32). Run by the owner; the
# new password is generated here and never printed.
#
#   deploy/rotate-db-password.sh            # checks only, changes nothing
#   deploy/rotate-db-password.sh --rotate
#
# Consumers (2026-12-02 inventory): the analysis Jobs read PGUSER/PGPASSWORD/
# PGDATABASE from validation-postgres-secret (new Jobs pick up the new value).
# BioID's API, workers and MCP do not use the database. The script refuses
# while any deployment or CronJob carries a password inline in an env value
# (the legacy validation-api and validation-worker did): those would break.
# mdval: its pods and Jobs reference no database credential, but confirm with
# its owner before rotating.
set -euo pipefail
NS=ceitec-biodata-ns
SECRET=validation-postgres-secret

inline=$(kubectl -n $NS get deploy,cronjob,statefulset -o json | python3 -c '
import json, re, sys
for x in json.load(sys.stdin)["items"]:
    spec = x["spec"].get("template") or x["spec"]["jobTemplate"]["spec"]["template"]
    for c in spec["spec"].get("containers", []) + spec["spec"].get("initContainers", []):
        if any(re.search(r"://[^/@\s]*:[^/@\s]*@", str(e.get("value", ""))) for e in c.get("env", [])):
            print(x["kind"] + "/" + x["metadata"]["name"])')
if [ -n "$inline" ]; then
  echo "REFUSE: a password inline in an env value (switch to secretKeyRef or retire):"
  echo "$inline"
  exit 1
fi
echo "no inline database credentials"
[ "${1:-}" = "--rotate" ] || { echo "checks passed; run with --rotate to rotate"; exit 0; }

user=$(kubectl -n $NS get secret $SECRET -o jsonpath='{.data.POSTGRES_USER}' | base64 -d)
new=$(openssl rand -hex 24)
# over stdin: the password is in no command line, here or in the pod
printf 'ALTER ROLE "%s" PASSWORD %s;\n' "$user" "'$new'" \
  | kubectl -n $NS exec -i deploy/validation-postgres -- psql -q -v ON_ERROR_STOP=1 -U "$user" -d postgres
patch=$(mktemp); chmod 600 "$patch"; trap 'rm -f "$patch"' EXIT
printf '{"stringData":{"POSTGRES_PASSWORD":"%s"}}' "$new" > "$patch"
kubectl -n $NS patch secret $SECRET --patch-file "$patch"
unset new
echo "rotated: the role and $SECRET. Running Jobs keep the old value until they are recreated."

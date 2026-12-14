#!/usr/bin/env bash
# Revert api/worker/beat to the previous task-definition revision (or a given one).
# Usage: deploy/aws/rollback.sh            # previous revision of each family
#        deploy/aws/rollback.sh 41         # explicit revision number for all three
# The database is NOT downgraded: migrations are expand-only, so older code runs on the newer schema.
set -euo pipefail
CLUSTER="${CLUSTER:-aidash}"
for svc in aidash-api aidash-worker aidash-beat; do
  current=$(aws ecs describe-services --cluster "$CLUSTER" --services "$svc" --query 'services[0].taskDefinition' --output text)
  rev="${1:-$(( ${current##*:} - 1 ))}"
  echo "==> $svc: ${current##*/} -> $svc:$rev"
  aws ecs update-service --cluster "$CLUSTER" --service "$svc" --task-definition "$svc:$rev" >/dev/null
done
aws ecs wait services-stable --cluster "$CLUSTER" --services aidash-api aidash-worker aidash-beat
echo "==> rolled back"

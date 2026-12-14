#!/usr/bin/env bash
# Roll out an image to ECS Fargate: run migrations as a one-off task, then update api/worker/beat.
# Usage: deploy/aws/deploy.sh <image-uri>
# Requires env: CLUSTER (default aidash), AWS_REGION; services aidash-api / aidash-worker / aidash-beat and
# task-definition families of the same names (created once from deploy/aws/taskdef.json, see docs/DEPLOYMENT.md).
# Safety: migrations are additive/backward-compatible (expand -> contract), so the previous image keeps working
# against the new schema and rollback.sh can revert the code without a schema downgrade.
set -euo pipefail
IMAGE="${1:?usage: deploy.sh <image-uri>}"
CLUSTER="${CLUSTER:-aidash}"
SUBNETS="${SUBNETS:?comma-separated private subnet ids}"
SECURITY_GROUP="${SECURITY_GROUP:?app security group id}"

register() { # family -> new task definition ARN using $IMAGE
  local family="$1"
  aws ecs describe-task-definition --task-definition "$family" --query taskDefinition --output json \
    | jq --arg img "$IMAGE" 'del(.taskDefinitionArn,.revision,.status,.requiresAttributes,.compatibilities,.registeredAt,.registeredBy)
        | .containerDefinitions |= map(.image = $img)' > "/tmp/$family.json"
  aws ecs register-task-definition --cli-input-json "file:///tmp/$family.json" --query taskDefinition.taskDefinitionArn --output text
}

echo "==> registering task definitions for $IMAGE"
API_TD=$(register aidash-api); WORKER_TD=$(register aidash-worker); BEAT_TD=$(register aidash-beat)

echo "==> running migrations"
TASK=$(aws ecs run-task --cluster "$CLUSTER" --launch-type FARGATE --task-definition "$API_TD" \
  --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SECURITY_GROUP],assignPublicIp=DISABLED}" \
  --overrides '{"containerOverrides":[{"name":"app","command":["python","-m","app.cli","migrate"]}]}' \
  --query 'tasks[0].taskArn' --output text)
aws ecs wait tasks-stopped --cluster "$CLUSTER" --tasks "$TASK"
CODE=$(aws ecs describe-tasks --cluster "$CLUSTER" --tasks "$TASK" --query 'tasks[0].containers[0].exitCode' --output text)
[ "$CODE" = "0" ] || { echo "migration failed (exit $CODE); nothing was rolled out"; exit 1; }

echo "==> updating services (deployment circuit breaker rolls back automatically on failed health checks)"
aws ecs update-service --cluster "$CLUSTER" --service aidash-worker --task-definition "$WORKER_TD" >/dev/null
aws ecs update-service --cluster "$CLUSTER" --service aidash-beat --task-definition "$BEAT_TD" >/dev/null
aws ecs update-service --cluster "$CLUSTER" --service aidash-api --task-definition "$API_TD" >/dev/null
aws ecs wait services-stable --cluster "$CLUSTER" --services aidash-api aidash-worker aidash-beat
echo "==> deployed $IMAGE"

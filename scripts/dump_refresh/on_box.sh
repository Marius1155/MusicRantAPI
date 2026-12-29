#!/bin/bash
# usage: on_box.sh [timeout-sec] < script    runs stdin as root on the refresh box over SSM
# IID=<instance-id> targets another instance.
export AWS_PAGER="" AWS_DEFAULT_REGION=eu-central-1 AWS_DEFAULT_OUTPUT=text
T=${1:-120}
[ -n "$IID" ] || IID=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names musicrant-dumpsync \
  --query 'AutoScalingGroups[0].Instances[?LifecycleState==`InService`]|[0].InstanceId')
case "$IID" in i-*) ;; *) echo "no box running" >&2; exit 2;; esac
PARAMS=$(python3 -c "import json,sys; print(json.dumps({'commands':[sys.stdin.read()],'executionTimeout':[sys.argv[1]]}))" "$T")
CID=$(aws ssm send-command --instance-ids "$IID" --document-name AWS-RunShellScript \
  --parameters "$PARAMS" --query Command.CommandId) || exit 1
for i in $(seq 1 $((T / 4 + 10))); do
  sleep 4
  ST=$(aws ssm get-command-invocation --command-id "$CID" --instance-id "$IID" --query Status 2>/dev/null)
  case "$ST" in Success|Failed|TimedOut|Cancelled) break;; esac
done
aws ssm get-command-invocation --command-id "$CID" --instance-id "$IID" \
  --query '[StandardOutputContent,StandardErrorContent]'
[ "$ST" = Success ] || { echo "[ssm status: ${ST:-unknown}]" >&2; exit 1; }

#!/usr/bin/env bash
# Turn the dev backend on and off, so it only costs money while you're testing.
#
#   scripts/dev.sh up            app DB, NAT, load balancer, Valkey, 1 Spot task per service
#   scripts/dev.sh up --search   the same plus Meilisearch
#   scripts/dev.sh search [on|off]
#   scripts/dev.sh down          everything off, search included (safe to run twice)
#   scripts/dev.sh status
#
# Dev only: every service runs one task on FARGATE_SPOT. Production wants the API's first
# task on regular FARGATE (NEEDS_MARIUS.md M21), which this script would undo.
#
# Reads ~/.config/musicrant/dev.env (override with MUSICRANT_DEV_ENV):
#   CLOUDFLARE_API_TOKEN  token with Zone > DNS > Edit on musicrant.app
#   CLOUDFLARE_ZONE_ID    musicrant.app's zone id (Cloudflare dashboard > Overview > API)
#   ORIGIN_AUTH_HEADER    the X-Origin-Auth value Cloudflare adds to requests
set -euo pipefail

export AWS_REGION=eu-central-1
export AWS_PAGER=""

HERE="$(cd "$(dirname "$0")" && pwd)"
TEMPLATE="$HERE/../infra/cloudformation/dev-runtime.yaml"
CONFIG="${MUSICRANT_DEV_ENV:-$HOME/.config/musicrant/dev.env}"

STACK=musicrant-dev
CLUSTER=musicrant
SERVICES=(musicrant-api musicrant-worker musicrant-beat)
DATABASES=(musicrant-app)
NAT_ASG=musicrant-fck-nat
MEILI_INSTANCE=i-08a2d796879cc39a6
SECRET=musicrant/app
API_HOST=api.musicrant.app

log() { printf '%s  %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
# Background jobs in a script ignore Ctrl+C, so take the whole process group down with us.
trap 'trap - INT TERM; kill 0' INT TERM

load_config() {
  [[ -f "$CONFIG" ]] || die "missing $CONFIG (see the top of this script)"
  # shellcheck disable=SC1090
  source "$CONFIG"
  local v
  for v in CLOUDFLARE_API_TOKEN CLOUDFLARE_ZONE_ID ORIGIN_AUTH_HEADER; do
    [[ -n "${!v:-}" ]] || die "$v is not set in $CONFIG"
  done
}

# Runs the given functions in parallel; fails if any of them failed. set -e is off inside
# them (they run under `parallel ... || die`), so each one returns 1 on its own failures.
parallel() {
  local pids=() fn rc=0
  for fn in "$@"; do "$fn" & pids+=($!); done
  for pid in "${pids[@]}"; do wait "$pid" || rc=1; done
  return $rc
}

# databases

db_state() { aws rds describe-db-instances --db-instance-identifier "$1" --query 'DBInstances[0].DBInstanceStatus' --output text; }

db_on() {
  local db=$1 s
  while true; do
    s=$(db_state "$db") || die "$db: not found"
    case $s in
      available) log "$db: available"; return ;;
      stopped) log "$db: starting"; aws rds start-db-instance --db-instance-identifier "$db" >/dev/null || true ;;
    esac
    sleep 15
  done
}

db_off() {
  local db=$1 s
  while true; do
    s=$(db_state "$db") || die "$db: not found"
    case $s in
      stopped|stopping) log "$db: off"; return ;;
      available) log "$db: stopping"; aws rds stop-db-instance --db-instance-identifier "$db" >/dev/null || true ;;
    esac
    sleep 15
  done
}

dbs_on() { local db; for db in "${DATABASES[@]}"; do db_on "$db" & done; wait_all; }
dbs_off() { local db; for db in "${DATABASES[@]}"; do db_off "$db" & done; wait_all; }
wait_all() { local rc=0 pid; for pid in $(jobs -p); do wait "$pid" || rc=1; done; return $rc; }

# NAT

nat_on() {
  aws autoscaling update-auto-scaling-group --auto-scaling-group-name "$NAT_ASG" \
    --min-size 1 --max-size 1 --desired-capacity 1 || return 1
  log "nat: waiting for the instance"
  until [[ $(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$NAT_ASG" \
      --query 'length(AutoScalingGroups[0].Instances[?LifecycleState==`InService`])' --output text) -ge 1 ]]; do
    sleep 10
  done
  log "nat: on"
}

nat_off() {
  aws autoscaling update-auto-scaling-group --auto-scaling-group-name "$NAT_ASG" \
    --min-size 0 --desired-capacity 0
  log "nat: off"
}

# load balancer + Valkey (the stack)

stack_status() {
  aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE
}

stack_output() {
  local v
  v=$(aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text)
  # The CLI prints "None" for a missing output; never let that reach the secret or DNS.
  [[ -n $v && $v != None ]] || die "stack output $1 is missing (stack status: $(stack_status))"
  echo "$v"
}

stack_on() {
  local s; s=$(stack_status)
  case $s in
    CREATE_IN_PROGRESS)
      log "stack: waiting for an earlier create to finish"
      aws cloudformation wait stack-create-complete --stack-name "$STACK" || return 1 ;;
    UPDATE_IN_PROGRESS|UPDATE_COMPLETE_CLEANUP_IN_PROGRESS)
      log "stack: waiting for an earlier update to finish"
      aws cloudformation wait stack-update-complete --stack-name "$STACK" || return 1 ;;
    DELETE_IN_PROGRESS)
      log "stack: waiting for the previous delete"
      aws cloudformation wait stack-delete-complete --stack-name "$STACK" ;;
    ROLLBACK_COMPLETE|ROLLBACK_FAILED|DELETE_FAILED)
      log "stack: removing a failed earlier attempt ($s)"
      aws cloudformation delete-stack --stack-name "$STACK"
      aws cloudformation wait stack-delete-complete --stack-name "$STACK" ;;
  esac
  log "stack: creating the load balancer and Valkey (about 10 minutes)"
  aws cloudformation deploy --stack-name "$STACK" --template-file "$TEMPLATE" \
    --parameter-overrides "OriginAuthHeader=$ORIGIN_AUTH_HEADER" \
    --no-fail-on-empty-changeset >/dev/null || return 1
  log "stack: on"
}

stack_off() {
  if [[ $(stack_status) == NONE ]]; then log "stack: off"; return; fi
  log "stack: deleting the load balancer and Valkey"
  aws cloudformation delete-stack --stack-name "$STACK"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK"
  log "stack: off"
}

# The Valkey endpoint is the same on every rebuild, but if AWS ever hands out another one
# the tasks would start against a dead address, so REDIS_URL is checked and fixed here.
sync_redis_url() {
  local host; host=$(stack_output RedisHost)
  aws secretsmanager get-secret-value --secret-id "$SECRET" --query SecretString --output text |
    NEW_HOST="$host" python3 -c '
import json, os, re, sys
d = json.load(sys.stdin)
new = re.sub(r"^(\w+://(?:[^@/]*@)?)[^/:]+", lambda m: m.group(1) + os.environ["NEW_HOST"], d["REDIS_URL"])
if new == d["REDIS_URL"]:
    sys.exit(3)
d["REDIS_URL"] = new
sys.stdout.write(json.dumps(d))
' > "$TMP/secret.json" && rc=0 || rc=$?
  case $rc in
    3) log "redis: REDIS_URL already points at $host" ;;
    0) aws secretsmanager put-secret-value --secret-id "$SECRET" --secret-string "file://$TMP/secret.json" >/dev/null
       log "redis: REDIS_URL updated to $host" ;;
    *) die "could not read REDIS_URL from $SECRET" ;;
  esac
  rm -f "$TMP/secret.json"
}

# Cloudflare DNS: point api.musicrant.app at the new load balancer.

cf() {
  local args=(-fsS -X "$1" "https://api.cloudflare.com/client/v4/zones/$CLOUDFLARE_ZONE_ID/$2"
    -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" -H "Content-Type: application/json")
  [[ -n ${3:-} ]] && args+=(--data "$3")
  curl "${args[@]}"
}

dns_on() {
  local target record id current
  target=$(stack_output LoadBalancerDns)
  record=$(cf GET "dns_records?type=CNAME&name=$API_HOST")
  id=$(python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r[0]["id"] if r else "")' <<<"$record")
  current=$(python3 -c 'import json,sys; r=json.load(sys.stdin)["result"]; print(r[0]["content"] if r else "")' <<<"$record")
  if [[ -z $id ]]; then
    cf POST dns_records "{\"type\":\"CNAME\",\"name\":\"$API_HOST\",\"content\":\"$target\",\"proxied\":true}" >/dev/null
    log "dns: created $API_HOST -> $target"
  elif [[ $current != "$target" ]]; then
    cf PATCH "dns_records/$id" "{\"content\":\"$target\",\"proxied\":true}" >/dev/null
    log "dns: $API_HOST -> $target"
  else
    log "dns: already points at $target"
  fi
}

# ECS

services_on() {
  local svc
  for svc in "${SERVICES[@]}"; do
    # A new deployment so the tasks read the current secret (REDIS_URL may have changed).
    aws ecs update-service --cluster "$CLUSTER" --service "$svc" --desired-count 1 \
      --capacity-provider-strategy capacityProvider=FARGATE_SPOT,weight=1 \
      --force-new-deployment >/dev/null
  done
  log "ecs: 1 Spot task per service requested; waiting for them to be healthy"
  aws ecs wait services-stable --cluster "$CLUSTER" --services "${SERVICES[@]}"
  log "ecs: on"
}

services_off() {
  local svc
  for svc in "${SERVICES[@]}"; do
    aws ecs update-service --cluster "$CLUSTER" --service "$svc" --desired-count 0 >/dev/null
  done
  log "ecs: 0 tasks"
}

api_check() {
  local i code
  for i in $(seq 1 30); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "https://$API_HOST/health" || true)
    if [[ $code == 200 ]]; then log "api: https://$API_HOST/health is up"; return; fi
    sleep 10
  done
  die "https://$API_HOST/health still answers $code after 5 minutes"
}

# search (Meilisearch EC2)

meili_state() { aws ec2 describe-instances --instance-ids "$MEILI_INSTANCE" --query 'Reservations[0].Instances[0].State.Name' --output text; }

search_on() {
  local s
  while true; do
    s=$(meili_state)
    case $s in
      running) log "search: on"; return ;;
      stopped) log "search: starting"; aws ec2 start-instances --instance-ids "$MEILI_INSTANCE" >/dev/null || true ;;
    esac
    sleep 10
  done
}

search_off() {
  case $(meili_state) in
    running|pending)
      aws ec2 stop-instances --instance-ids "$MEILI_INSTANCE" >/dev/null
      log "search: stopping" ;;
    *) log "search: off" ;;
  esac
}

# commands

cmd_up() {
  local with_search=${1:-}
  load_config
  TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
  local parts=(dbs_on nat_on stack_on)
  [[ $with_search == --search ]] && parts+=(search_on)
  parallel "${parts[@]}" || die "a part failed to start (see above); run '$0 down' to clean up"
  sync_redis_url
  dns_on
  services_on
  api_check
  log "up. Run '$0 down' when you're done."
}

cmd_down() {
  services_off
  parallel stack_off nat_off dbs_off search_off
  log "down. Databases restart on their own after 7 days stopped; run this again to stop them."
}

cmd_status() {
  local db svc
  for db in "${DATABASES[@]}"; do printf '%-18s %s\n' "$db" "$(db_state "$db")"; done
  printf '%-18s %s\n' "nat" "$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$NAT_ASG" \
    --query 'AutoScalingGroups[0].DesiredCapacity' --output text) instance(s)"
  printf '%-18s %s\n' "alb + valkey" "$(stack_status)"
  printf '%-18s %s\n' "search" "$(meili_state)"
  for svc in "${SERVICES[@]}"; do
    printf '%-18s %s\n' "$svc" "$(aws ecs describe-services --cluster "$CLUSTER" --services "$svc" \
      --query 'services[0].[runningCount,desiredCount]' --output text | awk '{print $1" running / "$2" wanted"}')"
  done
}

case "${1:-}" in
  up) cmd_up "${2:-}" ;;
  down) cmd_down ;;
  search)
    case "${2:-on}" in
      on) search_on ;;
      off) search_off ;;
      *) die "usage: $0 search [on|off]" ;;
    esac ;;
  status) cmd_status ;;
  *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac

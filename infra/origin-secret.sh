#!/usr/bin/env bash
# Lock the ALB so it only serves requests carrying Cloudflare's secret origin header.
#
# The ALB security group already limits ingress to Cloudflare's IP ranges, but those
# ranges are shared by every Cloudflare customer -- anyone can point their own free
# Cloudflare account at our origin hostname and their traffic arrives from an allowed
# IP. This header is the thing an attacker's Cloudflare account cannot reproduce.
#
# Usage (secret is read from the environment, never passed as an argument, so it stays
# out of shell history and process listings):
#
#   export ORIGIN_SECRET=<the value you set in the Cloudflare transform rule>
#   ./infra/origin-secret.sh probe      # confirm the header is arriving; changes nothing
#   ./infra/origin-secret.sh apply      # start rejecting requests without it
#   ./infra/origin-secret.sh status
#   ./infra/origin-secret.sh rollback   # revert to serving everything
#
# Run `probe` first and only run `apply` if it passes. Applying before the Cloudflare
# rule exists takes the API down.

set -euo pipefail

REGION=eu-central-1
HEADER_NAME=X-Origin-Auth
LISTENER=arn:aws:elasticloadbalancing:eu-central-1:314415809566:listener/app/musicrant-alb/6af3fa6886c5de96/1f22455c74857209
TARGET_GROUP=arn:aws:elasticloadbalancing:eu-central-1:314415809566:targetgroup/musicrant-api-tg/52a4bbee8f3733db
PROBE_PATH=/__origin-check
PROBE_PRIORITY=1
ALLOW_PRIORITY=10

require_secret() {
  : "${ORIGIN_SECRET:?set ORIGIN_SECRET first (see header of this script)}"
  # Tolerate copy-paste damage: strip stray whitespace/newlines and downcase. ALB matches
  # header values case-insensitively, so uppercase hex carries identical entropy and
  # downcasing it loses nothing -- it just makes what we send match what we store.
  ORIGIN_SECRET="$(printf '%s' "$ORIGIN_SECRET" | tr -d '[:space:]' | tr 'A-F' 'a-f')"
  # After that, still require hex: ALB treats * and ? in a rule value as wildcards, and
  # base64's mixed case would collapse under case-insensitive matching.
  if [[ ! "$ORIGIN_SECRET" =~ ^[0-9a-f]{32,128}$ ]]; then
    local bad
    bad=$(printf '%s' "$ORIGIN_SECRET" | tr -d '0-9a-f' | fold -w1 | sort -u | tr -d '\n')
    echo "ORIGIN_SECRET is not usable as an ALB header value." >&2
    echo "  length after trimming: ${#ORIGIN_SECRET}  (need 32-128)" >&2
    [[ -n "$bad" ]] && echo "  non-hex characters found: $bad" >&2
    echo "  Generate one with:  openssl rand -hex 32" >&2
    echo "  (whatever you use here must also be the value in the Cloudflare transform rule)" >&2
    exit 1
  fi
}

header_condition() {
  printf '[{"Field":"http-header","HttpHeaderConfig":{"HttpHeaderName":"%s","Values":["%s"]}}]' \
    "$HEADER_NAME" "$ORIGIN_SECRET"
}

rule_arn_at() {  # $1 = priority
  aws elbv2 describe-rules --listener-arn "$LISTENER" --region "$REGION" \
    --query "Rules[?Priority=='$1'].RuleArn" --output text
}

delete_rule_at() {
  local arn; arn=$(rule_arn_at "$1")
  [[ -n "$arn" && "$arn" != "None" ]] && aws elbv2 delete-rule --rule-arn "$arn" --region "$REGION" || true
}

# Create a temp rule at PROBE_PRIORITY, curl through Cloudflare, tear it down.
# Echoes "PASS"/"FAIL". $1 = label, $2 = conditions JSON, $3 = marker body.
try_rule() {
  local label="$1" conditions="$2" marker="$3" body="" i
  delete_rule_at "$PROBE_PRIORITY"
  aws elbv2 create-rule --listener-arn "$LISTENER" --region "$REGION" \
    --priority "$PROBE_PRIORITY" --conditions "$conditions" \
    --actions "[{\"Type\":\"fixed-response\",\"FixedResponseConfig\":{\"StatusCode\":\"200\",\"ContentType\":\"text/plain\",\"MessageBody\":\"$marker\"}}]" \
    >/dev/null
  # Retry: rule propagation is usually seconds but not instant. Cache-buster + no-cache so
  # a Cloudflare-cached 404 can't masquerade as a failing rule.
  for i in 1 2 3; do
    sleep 8
    body=$(curl -s --max-time 20 -H 'Cache-Control: no-cache' \
      "https://api.musicrant.app${PROBE_PATH}?cb=${i}$$" || true)
    [[ "$body" == "$marker" ]] && break
  done
  delete_rule_at "$PROBE_PRIORITY"
  if [[ "$body" == "$marker" ]]; then
    echo "  PASS  $label"
    return 0
  fi
  echo "  FAIL  $label  (got: '${body:0:80}')"
  return 1
}

case "${1:-}" in
  diagnose)
    require_secret
    echo "Running three tests to isolate where the chain breaks."
    echo ""

    echo "1/3 - can an ALB rule on $PROBE_PATH fire at all? (no header condition)"
    if ! try_rule "ALB rules work" \
        "$(printf '[{"Field":"path-pattern","Values":["%s"]}]' "$PROBE_PATH")" "alb-ok"; then
      echo ""
      echo "=> The ALB itself isn't matching. Not a Cloudflare problem. Either traffic for this"
      echo "   hostname isn't reaching this load balancer, or something is answering ahead of it."
      exit 1
    fi

    echo "2/3 - is $HEADER_NAME arriving at all? (matches ANY value)"
    if ! try_rule "$HEADER_NAME present" \
        "$(printf '[{"Field":"path-pattern","Values":["%s"]},{"Field":"http-header","HttpHeaderConfig":{"HttpHeaderName":"%s","Values":["*"]}}]' \
            "$PROBE_PATH" "$HEADER_NAME")" "header-present"; then
      echo ""
      echo "=> ALB rules work, but the header is NOT arriving. The problem is on the Cloudflare side:"
      echo "   - was the rule Deployed, or just saved as a draft?"
      echo "   - is it under Rules > Transform Rules > *Modify Request Header* (not Response Header,"
      echo "     not a Managed Transform)?"
      echo "   - does its filter actually match api.musicrant.app? 'All incoming requests' is safest."
      echo "   - is it in the musicrant.app zone (not another zone in the account)?"
      echo "   - header name must be exactly: $HEADER_NAME"
      exit 1
    fi

    echo "3/3 - does its value match ORIGIN_SECRET?"
    if ! try_rule "value matches" "$(printf '[{"Field":"path-pattern","Values":["%s"]},%s]' \
        "$PROBE_PATH" "$(header_condition | sed 's/^\[//;s/\]$//')")" "value-ok"; then
      echo ""
      echo "=> The header IS arriving, but with a different value than \$ORIGIN_SECRET."
      echo "   Cloudflare is sending something; your shell has something else. Re-copy the value"
      echo "   from the Cloudflare rule into ORIGIN_SECRET (watch for a truncated paste or an"
      echo "   accidental leading/trailing character), then run: $0 diagnose"
      exit 1
    fi

    echo ""
    echo "All three pass - safe to run: $0 apply"
    ;;

  probe)
    require_secret
    echo "Creating temporary probe rule at priority $PROBE_PRIORITY ..."
    delete_rule_at "$PROBE_PRIORITY"
    aws elbv2 create-rule --listener-arn "$LISTENER" --region "$REGION" \
      --priority "$PROBE_PRIORITY" \
      --conditions "$(printf '[{"Field":"path-pattern","Values":["%s"]},{"Field":"http-header","HttpHeaderConfig":{"HttpHeaderName":"%s","Values":["%s"]}}]' \
          "$PROBE_PATH" "$HEADER_NAME" "$ORIGIN_SECRET")" \
      --actions '[{"Type":"fixed-response","FixedResponseConfig":{"StatusCode":"200","ContentType":"text/plain","MessageBody":"origin-header-ok"}}]' \
      >/dev/null
    echo "Waiting 10s for the rule to take effect ..."
    sleep 10
    body=$(curl -s --max-time 20 "https://api.musicrant.app${PROBE_PATH}" || true)
    echo "Cleaning up the probe rule ..."
    delete_rule_at "$PROBE_PRIORITY"
    if [[ "$body" == "origin-header-ok" ]]; then
      echo "PASS - Cloudflare is sending $HEADER_NAME with the expected value. Safe to run: $0 apply"
    else
      echo "FAIL - header not arriving (got: '${body:0:120}'). Do NOT run apply."
      echo "Check the Cloudflare transform rule: action must be Set (not Add), header name $HEADER_NAME,"
      echo "and the rule must match this hostname."
      exit 1
    fi
    ;;

  apply)
    require_secret
    echo "Adding allow rule at priority $ALLOW_PRIORITY ..."
    delete_rule_at "$ALLOW_PRIORITY"
    aws elbv2 create-rule --listener-arn "$LISTENER" --region "$REGION" \
      --priority "$ALLOW_PRIORITY" \
      --conditions "$(header_condition)" \
      --actions "[{\"Type\":\"forward\",\"TargetGroupArn\":\"$TARGET_GROUP\"}]" >/dev/null
    echo "Switching default action to 403 ..."
    aws elbv2 modify-listener --listener-arn "$LISTENER" --region "$REGION" \
      --default-actions '[{"Type":"fixed-response","FixedResponseConfig":{"StatusCode":"403","ContentType":"text/plain","MessageBody":"Forbidden"}}]' \
      >/dev/null
    sleep 8
    echo -n "through Cloudflare: "; curl -s -o /dev/null -w "%{http_code}\n" --max-time 20 https://api.musicrant.app/health
    echo "Expect 200 above. Anything else -> run: $0 rollback"
    ;;

  rollback)
    echo "Restoring default forward and removing the allow rule ..."
    aws elbv2 modify-listener --listener-arn "$LISTENER" --region "$REGION" \
      --default-actions "[{\"Type\":\"forward\",\"TargetGroupArn\":\"$TARGET_GROUP\"}]" >/dev/null
    delete_rule_at "$ALLOW_PRIORITY"
    delete_rule_at "$PROBE_PRIORITY"
    sleep 5
    echo -n "through Cloudflare: "; curl -s -o /dev/null -w "%{http_code}\n" --max-time 20 https://api.musicrant.app/health
    ;;

  status)
    echo "=== listener default action ==="
    aws elbv2 describe-listeners --listener-arns "$LISTENER" --region "$REGION" \
      --query 'Listeners[0].DefaultActions[0].Type' --output text
    echo "=== rules (header values redacted) ==="
    aws elbv2 describe-rules --listener-arn "$LISTENER" --region "$REGION" \
      --query 'Rules[].{Priority:Priority,Conditions:Conditions[].Field,Action:Actions[0].Type}' --output json
    echo "=== live ==="
    curl -s -o /dev/null -w "https://api.musicrant.app/health -> %{http_code}\n" --max-time 20 https://api.musicrant.app/health
    ;;

  *)
    echo "usage: ORIGIN_SECRET=<hex> $0 {diagnose|probe|apply|status|rollback}" >&2
    exit 1
    ;;
esac

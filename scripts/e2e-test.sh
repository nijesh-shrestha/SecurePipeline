#!/usr/bin/env bash
# scripts/e2e-test.sh — M6 E2E integration test driver.
#
# Usage (as called by .github/workflows/e2e.yml):
#   e2e-test.sh fire            → fire a simulated webhook, emit job_id output
#   e2e-test.sh wait <job_id>   → poll agent:events until COMPLETED/FAILED (timeout 10m)
#   e2e-test.sh verify          → assert report exists in agent-service API
#   e2e-test.sh verify-github   → assert GitHub commit status was posted
#
# Can also be run locally:
#   GATEWAY_URL=http://localhost:4000 bash scripts/e2e-test.sh fire
#
# Source of truth: CLAUDE.md M6 gate.

set -euo pipefail

GATEWAY_URL="${GATEWAY_URL:-http://localhost:4000}"
AGENT_URL="${AGENT_URL:-http://localhost:8000}"
REDIS_HOST="${REDIS_HOST:-localhost}"
REDIS_PORT="${REDIS_PORT:-16379}"           # host-side port from docker-compose.yml
REDIS_PASSWORD="${REDIS_PASSWORD:-redis_local}"

# Synthetic PR data used across all subcommands (stable for a single run).
FAKE_REPO_ID=999999
FAKE_PR_NUMBER=42
FAKE_COMMIT_SHA="e2etest$(date +%s | tail -c 6)aaaa1234"
FAKE_DIFF_URL="https://api.github.com/repos/e2e-org/e2e-repo/pulls/${FAKE_PR_NUMBER}"

STATE_FILE="${TMPDIR:-/tmp}/e2e-state.env"

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

info()  { echo "[e2e] $*"; }
ok()    { echo "[e2e] ✓ $*"; }
fail()  { echo "[e2e] ✗ $*" >&2; exit 1; }

require_cmd() { command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"; }

# Build the HMAC-SHA256 signature GitHub appends to every webhook.
# Requires openssl (always available on GitHub-hosted runners and macOS/Linux).
hmac_sign() {
  local secret="$1" payload="$2"
  printf '%s' "$payload" | openssl dgst -sha256 -hmac "$secret" -hex | sed 's/^.* /sha256=/'
}

# Redis helper — works with or without a password.
redis_cmd() {
  if [ -n "$REDIS_PASSWORD" ]; then
    redis-cli -h "$REDIS_HOST" -p "$REDIS_PORT" -a "$REDIS_PASSWORD" --no-auth-warning "$@"
  else
    redis-cli -h "$REDIS_HOST" -p "$REDIS_PORT" "$@"
  fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Subcommand: fire
#   Sends a synthetic pull_request.opened webhook to the gateway and captures
#   the job_id returned in the 202 response.
# ─────────────────────────────────────────────────────────────────────────────
cmd_fire() {
  require_cmd curl
  require_cmd openssl

  local webhook_secret="${GITHUB_WEBHOOK_SECRET:-}"
  if [ -z "$webhook_secret" ]; then
    fail "GITHUB_WEBHOOK_SECRET is not set — cannot sign the webhook payload"
  fi

  local payload
  payload=$(cat <<EOF
{
  "action": "opened",
  "repository": {
    "id": ${FAKE_REPO_ID},
    "full_name": "e2e-org/e2e-repo"
  },
  "pull_request": {
    "number": ${FAKE_PR_NUMBER},
    "head": { "sha": "${FAKE_COMMIT_SHA}" },
    "diff_url": "${FAKE_DIFF_URL}"
  }
}
EOF
)

  local sig
  sig=$(hmac_sign "$webhook_secret" "$payload")

  info "Firing webhook → ${GATEWAY_URL}/api/v1/webhooks/github"
  local response
  response=$(curl -sf -X POST \
    -H "Content-Type: application/json" \
    -H "X-GitHub-Event: pull_request" \
    -H "X-Hub-Signature-256: ${sig}" \
    --data "$payload" \
    "${GATEWAY_URL}/api/v1/webhooks/github")

  info "Gateway response: $response"

  local job_id
  job_id=$(echo "$response" | grep -o '"job_id":"[^"]*"' | cut -d'"' -f4)
  if [ -z "$job_id" ]; then
    fail "Could not extract job_id from gateway response: $response"
  fi

  ok "Webhook accepted — job_id=$job_id"

  # Persist state for subsequent subcommands.
  {
    echo "E2E_JOB_ID=${job_id}"
    echo "E2E_COMMIT_SHA=${FAKE_COMMIT_SHA}"
    echo "E2E_PR_NUMBER=${FAKE_PR_NUMBER}"
  } > "$STATE_FILE"

  # Emit GitHub Actions step output (no-op outside CI).
  if [ "${GITHUB_OUTPUT:-}" != "" ]; then
    echo "job_id=${job_id}"   >> "$GITHUB_OUTPUT"
    echo "commit_sha=${FAKE_COMMIT_SHA}" >> "$GITHUB_OUTPUT"
  fi
}

# ─────────────────────────────────────────────────────────────────────────────
# Subcommand: wait <job_id>
#   Polls agent:events pub/sub (via Redis SUBSCRIBE) until the pipeline emits
#   COMPLETED or FAILED for the given job_id, or times out after 10 minutes.
#
#   Falls back to polling the HTTP reports API if redis-cli is unavailable.
# ─────────────────────────────────────────────────────────────────────────────
cmd_wait() {
  local job_id="${1:-}"
  if [ -z "$job_id" ]; then
    # Load from state file if not passed explicitly.
    [ -f "$STATE_FILE" ] && source "$STATE_FILE"
    job_id="${E2E_JOB_ID:-}"
  fi
  [ -z "$job_id" ] && fail "job_id required (pass as argument or run 'fire' first)"

  local timeout_secs=600   # 10 minutes
  local interval=5
  local elapsed=0

  info "Waiting for job ${job_id} to complete (timeout=${timeout_secs}s, polling every ${interval}s)..."

  while [ "$elapsed" -lt "$timeout_secs" ]; do
    sleep "$interval"
    elapsed=$((elapsed + interval))

    # Poll metrics + recent reports from the agent HTTP API.
    local reports_json
    reports_json=$(curl -sf "${AGENT_URL}/api/v1/reports?limit=20" 2>/dev/null || echo "[]")

    # Look for a report whose commit_sha matches our synthetic one.
    local status
    status=$(echo "$reports_json" | \
      grep -o "\"commit_sha\":\"${FAKE_COMMIT_SHA}[^\"]*\"" 2>/dev/null | head -1 || true)

    if echo "$reports_json" | grep -q "\"commit_sha\":\"${FAKE_COMMIT_SHA}"; then
      local report_status
      report_status=$(echo "$reports_json" | \
        python3 -c "
import sys, json
reports = json.load(sys.stdin)
for r in reports:
    if r.get('commit_sha','').startswith('${FAKE_COMMIT_SHA}'):
        print(r.get('status',''))
        break
" 2>/dev/null || echo "")

      if [ "$report_status" = "COMPLETED" ]; then
        ok "Pipeline COMPLETED after ${elapsed}s"
        return 0
      elif [ "$report_status" = "FAILED" ]; then
        fail "Pipeline FAILED for job ${job_id}"
      elif [ -n "$report_status" ]; then
        info "  status=${report_status} (${elapsed}s elapsed)"
      fi
    else
      info "  No matching report yet (${elapsed}s elapsed)"
    fi
  done

  fail "Timeout: pipeline did not complete within ${timeout_secs}s for job ${job_id}"
}

# ─────────────────────────────────────────────────────────────────────────────
# Subcommand: verify
#   Asserts the report exists and has the expected shape via the HTTP API.
# ─────────────────────────────────────────────────────────────────────────────
cmd_verify() {
  require_cmd curl
  require_cmd python3

  info "Verifying report API..."

  local reports_json
  reports_json=$(curl -sf "${AGENT_URL}/api/v1/reports?limit=50")

  local found
  found=$(echo "$reports_json" | python3 -c "
import sys, json
reports = json.load(sys.stdin)
matches = [r for r in reports if r.get('commit_sha','').startswith('${FAKE_COMMIT_SHA}')]
if matches:
    r = matches[0]
    print(f\"id={r['id']} status={r['status']} vuln={len(r.get('vulnerabilities',[]))} perf={len(r.get('performance_issues',[]))}\")
else:
    print('NOT_FOUND')
" 2>/dev/null || echo "PARSE_ERROR")

  if [ "$found" = "NOT_FOUND" ] || [ "$found" = "PARSE_ERROR" ]; then
    fail "Report not found in agent-service for commit ${FAKE_COMMIT_SHA}"
  fi
  ok "Report found: $found"

  # Verify /api/v1/reports/{id} detail endpoint works.
  local report_id
  report_id=$(echo "$reports_json" | python3 -c "
import sys, json
reports = json.load(sys.stdin)
matches = [r for r in reports if r.get('commit_sha','').startswith('${FAKE_COMMIT_SHA}')]
print(matches[0]['id'] if matches else '')
" 2>/dev/null || echo "")

  if [ -n "$report_id" ]; then
    local detail_json
    detail_json=$(curl -sf "${AGENT_URL}/api/v1/reports/${report_id}")
    ok "Report detail endpoint (/api/v1/reports/${report_id}) returned HTTP 200"

    # Ensure generated_tests field is present (even if empty string).
    if echo "$detail_json" | python3 -c "import sys,json; d=json.load(sys.stdin); assert 'generated_tests' in d" 2>/dev/null; then
      ok "generated_tests field present in detail response"
    else
      info "Warning: generated_tests field missing from detail — may be a partial run"
    fi
  fi

  # Verify gateway /healthz still up.
  curl -sf "${GATEWAY_URL}/healthz" >/dev/null
  ok "Gateway healthz still up"

  # Verify agent /healthz still up.
  curl -sf "${AGENT_URL}/healthz" >/dev/null
  ok "Agent-service healthz still up"

  ok "All verifications passed"
}

# ─────────────────────────────────────────────────────────────────────────────
# Subcommand: verify-github
#   Uses the GitHub REST API to confirm a commit status was posted by the
#   agent service for our test commit.  Requires E2E_GITHUB_TOKEN and
#   E2E_GITHUB_REPO (owner/repo).
# ─────────────────────────────────────────────────────────────────────────────
cmd_verify_github() {
  require_cmd curl

  local token="${E2E_GITHUB_TOKEN:-}"
  local repo="${E2E_GITHUB_REPO:-}"
  local sha="${E2E_COMMIT_SHA:-${FAKE_COMMIT_SHA}}"

  [ -z "$token" ] && fail "E2E_GITHUB_TOKEN is not set"
  [ -z "$repo"  ] && fail "E2E_GITHUB_REPO is not set (format: owner/repo)"

  info "Checking GitHub commit status for ${repo}@${sha}..."

  local statuses_json
  statuses_json=$(curl -sf \
    -H "Authorization: Bearer ${token}" \
    -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/${repo}/commits/${sha}/statuses")

  local found
  found=$(echo "$statuses_json" | python3 -c "
import sys, json
statuses = json.load(sys.stdin)
matches = [s for s in statuses if 'DevSecOps' in s.get('context','')]
if matches:
    s = matches[0]
    print(f\"context={s['context']} state={s['state']}\")
else:
    print('NOT_FOUND')
" 2>/dev/null || echo "PARSE_ERROR")

  if [ "$found" = "NOT_FOUND" ]; then
    fail "No DevSecOps commit status found on ${repo}@${sha}"
  elif [ "$found" = "PARSE_ERROR" ]; then
    fail "Could not parse GitHub statuses response"
  fi
  ok "GitHub commit status posted: $found"
}

# ─────────────────────────────────────────────────────────────────────────────
# Dispatch
# ─────────────────────────────────────────────────────────────────────────────
SUBCOMMAND="${1:-}"
shift || true

case "$SUBCOMMAND" in
  fire)           cmd_fire ;;
  wait)           cmd_wait "$@" ;;
  verify)         cmd_verify ;;
  verify-github)  cmd_verify_github ;;
  *)
    echo "Usage: e2e-test.sh <fire|wait [job_id]|verify|verify-github>" >&2
    exit 1
    ;;
esac

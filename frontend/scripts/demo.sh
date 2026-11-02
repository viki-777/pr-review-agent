#!/usr/bin/env bash
# M12 demo gate: start the dev server, then walk all three dashboard levels —
# projects index -> project page -> PR detail -> confirm each renders real
# content, then tear down. Exits non-zero if any level is empty or errors.
set -uo pipefail

cd "$(dirname "$0")/.."

REPO="Dev-an01/MoneyPlant"
PORT=$(( 40000 + (RANDOM % 5000) ))
BASE="http://127.0.0.1:${PORT}"
LOG="$(mktemp -t pr-dashboard-demo.XXXXXX)"
SERVER_PID=""

cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
  fi
  rm -f "$LOG"
}
trap cleanup EXIT

npx next dev -p "$PORT" >"$LOG" 2>&1 &
SERVER_PID=$!

# Poll for readiness bounded by a WALL-CLOCK deadline, not an iteration count.
# An iteration count times a per-request --max-time multiplies instead of
# bounding: 60 tries x 10s each is a 600s budget, not 60s.
READY=0
DEADLINE=$(( $(date +%s) + 60 ))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if curl -sf --max-time 5 -o /dev/null "$BASE/"; then
    READY=1
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "demo: dev server exited before becoming ready" >&2
    cat "$LOG" >&2
    exit 1
  fi
  sleep 1
done

if [ "$READY" -ne 1 ]; then
  echo "demo: server never became ready on $BASE/" >&2
  cat "$LOG" >&2
  exit 1
fi

MISSING=""

# --- Level 1: projects index lists the repo with a review count ---
INDEX_HTML=$(curl -sf --max-time 20 "$BASE/")
if [ -z "$INDEX_HTML" ]; then
  MISSING="index: empty response"
else
  echo "$INDEX_HTML" | grep -Fq "$REPO" || MISSING="index: repo not listed"
  # The repo's table row, isolated, must contain at least one nonzero count
  # cell (review count is one of several <td> integers in that row).
  INDEX_ROW=$(echo "$INDEX_HTML" | awk 'BEGIN{RS="<tr>"} index($0,"'"$REPO"'")')
  echo "$INDEX_ROW" | grep -Eq '<td[^>]*>[1-9][0-9]*</td>' \
    || MISSING="${MISSING:+$MISSING; }index: no nonzero review count for $REPO"
fi

# --- Level 2: project page lists at least one PR number ---
PR_NUM=""
if [ -z "$MISSING" ]; then
  PROJECT_HTML=$(curl -sf --max-time 20 "$BASE/r/${REPO%%/*}/${REPO#*/}")
  if [ -z "$PROJECT_HTML" ]; then
    MISSING="project: empty response"
  else
    PR_NUM=$(echo "$PROJECT_HTML" | grep -oE "/r/${REPO%%/*}/${REPO#*/}/[0-9]+" | head -1 | grep -oE '[0-9]+$')
    [ -n "$PR_NUM" ] || MISSING="project: no PR number found"
  fi
fi

# --- Level 3: PR detail shows a finding's severity and file path ---
if [ -z "$MISSING" ]; then
  PR_HTML=$(curl -sf --max-time 20 "$BASE/r/${REPO%%/*}/${REPO#*/}/${PR_NUM}")
  if [ -z "$PR_HTML" ]; then
    MISSING="pr detail: empty response"
  else
    echo "$PR_HTML" | grep -Eq 'severity-(CRITICAL|HIGH|MEDIUM|LOW|INFO)' \
      || MISSING="${MISSING:+$MISSING; }pr detail: no finding severity"
    echo "$PR_HTML" | grep -Eq 'class="loc mono">[^<]*\.[a-zA-Z0-9]+' \
      || MISSING="${MISSING:+$MISSING; }pr detail: no finding file path"
  fi
fi

if [ -n "$MISSING" ]; then
  echo "demo: $MISSING" >&2
  exit 1
fi

echo "DASHBOARD OK"
exit 0

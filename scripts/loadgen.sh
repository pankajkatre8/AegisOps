#!/usr/bin/env bash
# Continuously hit the demo frontend so there is live traffic to observe.
# Usage: ./scripts/loadgen.sh [requests_per_second] [duration_seconds]
set -euo pipefail
RPS="${1:-5}"
DURATION="${2:-0}"   # 0 = run forever
URL="http://localhost:8081/"
SLEEP=$(awk "BEGIN{print 1/$RPS}")
echo "load: $RPS req/s -> $URL (ctrl-C to stop)"
start=$(date +%s)
while true; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "$URL" || echo "000")
  ts=$(date +%T)
  printf "[%s] %s\n" "$ts" "$code"
  if [ "$DURATION" -ne 0 ] && [ $(( $(date +%s) - start )) -ge "$DURATION" ]; then
    break
  fi
  sleep "$SLEEP"
done

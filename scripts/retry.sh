#!/usr/bin/env bash
# retry.sh ATTEMPTS TIMEOUT_SECONDS -- command [args...]
#
# Runs the command with a per-attempt timeout, retrying with
# linear backoff (15s, 30s, ...) on failure. For network steps
# (npm fetches, deploys, downloads) where a transient connection
# error or a hung fetch should not fail the whole run: the
# timeout bounds a stuck attempt so the retry happens promptly
# instead of after the tool's own long idle timeout.
set -u
attempts="$1"; timeout_s="$2"; shift 2
[ "${1:-}" = "--" ] && shift
n=1
while true; do
  timeout "$timeout_s" "$@"
  code=$?
  if [ "$code" -eq 0 ]; then
    exit 0
  fi
  if [ "$n" -ge "$attempts" ]; then
    echo "retry: giving up after $n attempt(s), last exit $code: $*" >&2
    exit "$code"
  fi
  delay=$((n * 15))
  echo "retry: attempt $n failed (exit $code); retrying in ${delay}s: $*" >&2
  sleep "$delay"
  n=$((n + 1))
done

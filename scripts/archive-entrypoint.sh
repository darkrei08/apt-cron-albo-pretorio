#!/bin/sh
# Archive entrypoint: inject secrets from Infisical when a token is available,
# otherwise run with the rclone variables already present in the environment.
# APT_ARCHIVE_LOOP=1 repeats the run hourly (live Compose service only);
# canaries and one-shot runs keep the default single execution.
set -eu

# Partial Infisical config fails closed (ADR 0017): never silently fall back
# to plain environment credentials when one half of the identity is set.
if [ -n "${INFISICAL_TOKEN:-}" ] && [ -z "${INFISICAL_PROJECT_ID:-}" ]; then
  echo "INFISICAL_TOKEN set without INFISICAL_PROJECT_ID" >&2
  exit 2
fi
if [ -z "${INFISICAL_TOKEN:-}" ] && [ -n "${INFISICAL_PROJECT_ID:-}" ]; then
  echo "INFISICAL_PROJECT_ID set without INFISICAL_TOKEN" >&2
  exit 2
fi

run_once() {
  if [ -n "${INFISICAL_TOKEN:-}" ] && [ -n "${INFISICAL_PROJECT_ID:-}" ]; then
    if [ -n "${INFISICAL_DOMAIN:-}" ]; then
      exec infisical run \
        --domain="$INFISICAL_DOMAIN" \
        --token="$INFISICAL_TOKEN" \
        --projectId="$INFISICAL_PROJECT_ID" \
        --env="${INFISICAL_ENV:-prod}" \
        --path="${INFISICAL_PATH:-/rclone}" \
        -- python3 -u /app/apt_cron.py "$@"
    fi
    exec infisical run \
      --token="$INFISICAL_TOKEN" \
      --projectId="$INFISICAL_PROJECT_ID" \
      --env="${INFISICAL_ENV:-prod}" \
      --path="${INFISICAL_PATH:-/rclone}" \
      -- python3 -u /app/apt_cron.py "$@"
  fi
  exec python3 -u /app/apt_cron.py "$@"
}

if [ "${APT_ARCHIVE_LOOP:-}" = "1" ]; then
  # Loop mode must not use exec: run, report, sleep, repeat. A failed pass
  # never loses progress (per-act checkpoints) and retries next hour.
  interval="${APT_ARCHIVE_INTERVAL_SECONDS:-3600}"
  while true; do
    set +e
    if [ -n "${INFISICAL_TOKEN:-}" ] && [ -n "${INFISICAL_PROJECT_ID:-}" ]; then
      if [ -n "${INFISICAL_DOMAIN:-}" ]; then
        infisical run \
          --domain="$INFISICAL_DOMAIN" \
          --token="$INFISICAL_TOKEN" \
          --projectId="$INFISICAL_PROJECT_ID" \
          --env="${INFISICAL_ENV:-prod}" \
          --path="${INFISICAL_PATH:-/rclone}" \
          -- python3 -u /app/apt_cron.py "$@"
      else
        infisical run \
          --token="$INFISICAL_TOKEN" \
          --projectId="$INFISICAL_PROJECT_ID" \
          --env="${INFISICAL_ENV:-prod}" \
          --path="${INFISICAL_PATH:-/rclone}" \
          -- python3 -u /app/apt_cron.py "$@"
      fi
    else
      python3 -u /app/apt_cron.py "$@"
    fi
    status=$?
    set -e
    echo "archive pass finished with status ${status}; next pass in ${interval}s" >&2
    sleep "$interval"
  done
fi

run_once "$@"

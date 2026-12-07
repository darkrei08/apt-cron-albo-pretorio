#!/bin/sh
# Archive entrypoint: inject secrets from Infisical when a token is available,
# otherwise run with the rclone variables already present in the environment.
set -eu

if [ -n "${INFISICAL_TOKEN:-}" ] && [ -n "${INFISICAL_PROJECT_ID:-}" ]; then
  if [ -n "${INFISICAL_DOMAIN:-}" ]; then
    exec infisical run \
      --domain="$INFISICAL_DOMAIN" \
      --token="$INFISICAL_TOKEN" \
      --projectId="$INFISICAL_PROJECT_ID" \
      --env="${INFISICAL_ENV:-prod}" \
      --path="${INFISICAL_PATH:-/rclone}" \
      -- python3 /app/apt_cron.py --archive-private "$@"
  fi
  exec infisical run \
    --token="$INFISICAL_TOKEN" \
    --projectId="$INFISICAL_PROJECT_ID" \
    --env="${INFISICAL_ENV:-prod}" \
    --path="${INFISICAL_PATH:-/rclone}" \
    -- python3 /app/apt_cron.py --archive-private "$@"
fi

exec python3 /app/apt_cron.py --archive-private "$@"

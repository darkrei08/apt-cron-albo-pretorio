#!/bin/sh
# Archive entrypoint: inject secrets from Infisical when a token is available,
# otherwise run with the rclone variables already present in the environment.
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

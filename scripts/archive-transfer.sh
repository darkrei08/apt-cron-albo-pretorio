#!/bin/sh
set -eu

: "${ARCHIVE_SOURCE_DIR:?ARCHIVE_SOURCE_DIR is required}"
: "${ARCHIVE_VERSION_PATH:?ARCHIVE_VERSION_PATH is required}"
: "${ARCHIVE_DROPBOX_REMOTE:?ARCHIVE_DROPBOX_REMOTE is required}"
: "${ARCHIVE_DROPBOX_ROOT:?ARCHIVE_DROPBOX_ROOT is required}"
: "${ARCHIVE_DRIVE_REMOTE:?ARCHIVE_DRIVE_REMOTE is required}"
: "${ARCHIVE_DRIVE_ROOT:?ARCHIVE_DRIVE_ROOT is required}"

case "$ARCHIVE_VERSION_PATH" in
  sha256/*) ;;
  *)
    echo "ARCHIVE_VERSION_PATH must start with sha256/" >&2
    exit 2
    ;;
esac

digest=${ARCHIVE_VERSION_PATH#sha256/}
if [ "${#digest}" -ne 64 ] || ! printf '%s\n' "$digest" | grep -Eq '^[0-9a-f]{64}$'; then
  echo "ARCHIVE_VERSION_PATH must contain a 64-character lowercase SHA-256 digest" >&2
  exit 2
fi

case "$ARCHIVE_VERSION_PATH" in
  *..*|*//*|*' '*|*"'"*)
    echo "ARCHIVE_VERSION_PATH contains an unsafe path component" >&2
    exit 2
    ;;
esac

copy_and_verify() {
  remote=$1
  root=$2
  target="$remote:$root/$ARCHIVE_VERSION_PATH"
  rclone copy --immutable --check-first "$ARCHIVE_SOURCE_DIR" "$target"
  rclone check --download "$ARCHIVE_SOURCE_DIR" "$target"
}

copy_and_verify "$ARCHIVE_DROPBOX_REMOTE" "$ARCHIVE_DROPBOX_ROOT"
copy_and_verify "$ARCHIVE_DRIVE_REMOTE" "$ARCHIVE_DRIVE_ROOT"

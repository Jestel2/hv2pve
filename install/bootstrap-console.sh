#!/usr/bin/env bash
# Fresh Ubuntu entry point. No credentials are accepted or generated in this shell.
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo 'Run with sudo: sudo bash install/bootstrap-console.sh' >&2
  exit 1
fi
# Validate the OS before installing anything, including Python on minimal images.
. /etc/os-release
if [ "${ID:-}" != ubuntu ] || [ "${VERSION_ID:-}" != 24.04 ]; then
  echo 'This bootstrap currently supports Ubuntu Server 24.04 LTS.' >&2
  exit 1
fi
if ! command -v python3 >/dev/null; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y python3
fi
exec python3 "$(dirname "${BASH_SOURCE[0]}")/bootstrap_console.py" "$@"

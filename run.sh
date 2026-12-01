#!/usr/bin/env sh
set -eu
mkdir -p /data/diagnostics
cd /data/diagnostics
export PYTHONPATH="/app"
exec python -m grobro.cloud_setup.diagnostic_ingress

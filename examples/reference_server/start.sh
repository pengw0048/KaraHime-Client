#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
exec uv run --no-project --python 3.12 --with fastapi --with uvicorn \
    --with mlx-audio-separator==0.1.20 --with torch==2.8.0 \
    -m examples.reference_server.server

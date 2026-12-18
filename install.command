#!/bin/sh
set -eu
exec /bin/sh "$(dirname "$0")/scripts/manage.sh" install

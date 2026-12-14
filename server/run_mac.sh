#!/usr/bin/env sh
# Start the Seed server in Docker Desktop on macOS.
#
#   server/run_mac.sh PACKS CONFIG DATA           (or SEED_PACKS, SEED_CONFIG, SEED_DATA; arguments win)
#
# PACKS is the world-pack root (read only at /packs), CONFIG a directory that may hold server.json (read only at /config),
# DATA the one writable directory (/data: the token, later the saves). All three must already exist: every missing one is
# listed and nothing is started. The image is built from this checkout when it is not there yet (SEED_IMAGE names it),
# the container runs as you (so the token is yours to read), it is published on 127.0.0.1:SEED_PORT (default 8765), and
# the token's fingerprint is printed with where to read the token itself.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(dirname "$HERE")
NAME=run_mac.sh
IMAGE=${SEED_IMAGE:-the-seed/seed-server:0.1.0}
PACKS=${1:-${SEED_PACKS:-}}
CONFIG=${2:-${SEED_CONFIG:-}}
DATA=${3:-${SEED_DATA:-}}

missing=""
check() {     # check LABEL VALUE VARIABLE
    if [ -z "$2" ]; then
        missing="${missing}  $1: not given (argument or $3)
"
    elif [ ! -d "$2" ]; then
        missing="${missing}  $1: $2 is not an existing directory
"
    fi
}
check packs "$PACKS" SEED_PACKS
check config "$CONFIG" SEED_CONFIG
check data "$DATA" SEED_DATA
if [ -n "$missing" ]; then
    printf '%s: these mount sources are missing; nothing was started:\n%s' "$NAME" "$missing" >&2
    exit 2
fi
command -v docker >/dev/null 2>&1 || { echo "$NAME: docker is not installed" >&2; exit 2; }

SEED_PACKS=$(cd "$PACKS" && pwd -P)
SEED_CONFIG=$(cd "$CONFIG" && pwd -P)
SEED_DATA=$(cd "$DATA" && pwd -P)
SEED_UID=$(id -u)
SEED_GID=$(id -g)
SEED_PORT=${SEED_PORT:-8765}
SEED_IMAGE=$IMAGE
export SEED_PACKS SEED_CONFIG SEED_DATA SEED_UID SEED_GID SEED_PORT SEED_IMAGE

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    docker build -f "$HERE/Dockerfile" -t "$IMAGE" "$REPO"
fi
docker compose -f "$HERE/compose.yaml" up -d
container=$(docker compose -f "$HERE/compose.yaml" ps -q seed-server)
status=starting
tries=0
while [ "$tries" -lt 90 ]; do
    status=$(docker inspect --format '{{.State.Health.Status}}' "$container" 2>/dev/null || echo gone)
    case "$status" in healthy|unhealthy|gone) break ;; esac
    tries=$((tries + 1))
    sleep 1
done
token="$SEED_DATA/secrets/token"
echo "seed-server: $status, MCP at http://127.0.0.1:$SEED_PORT/mcp"
if [ -r "$token" ]; then
    echo "token fingerprint: $(shasum -a 256 < "$token" | cut -c1-8) (the server's log shows the same)"
    echo "the token itself is in $token: read it there and send it as the header 'Authorization: Bearer <token>'"
else
    echo "the token is not there yet; see: docker compose -f $HERE/compose.yaml logs" >&2
fi
[ "$status" = healthy ]

#!/usr/bin/env sh
# Start the Seed server in Docker Desktop on macOS, or stop it.
#
#   server/run_mac.sh [--protect-data] PACKS CONFIG DATA     (or SEED_PACKS, SEED_CONFIG, SEED_DATA; arguments win)
#   server/run_mac.sh down                                   (stop and remove the container)
#
# PACKS is the world-pack root (read only at /packs), CONFIG a directory that may hold server.json (read only at /config),
# DATA the one writable directory (/data: the token, later the saves). All three must already exist: every missing one is
# listed and nothing is started. DATA keeps the token, so it must be yours alone: a DATA that its group or others may
# enter or read (mode & 077) is refused with the one chmod that fixes it, and --protect-data runs that chmod first. The
# image is built from this checkout when it is not there yet (SEED_IMAGE names it), the container runs as you (so the
# token is yours to read), it is published on 127.0.0.1:SEED_PORT (default 8765), and the token's fingerprint is printed
# with where to read the token itself. `down` runs docker compose down --remove-orphans: it needs none of the three
# directories, which may be gone by then.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(dirname "$HERE")
NAME=run_mac.sh
IMAGE=${SEED_IMAGE:-the-seed/seed-server:0.1.0}
USAGE="usage: $NAME [--protect-data] PACKS CONFIG DATA | $NAME down"

protect=0
count=0
first=
second=
third=
for arg in "$@"; do
    case $arg in
        --protect-data) protect=1 ;;
        -*) printf '%s: unknown option\n%s\n' "$NAME" "$USAGE" >&2; exit 2 ;;
        *)
            count=$((count + 1))
            case $count in
                1) first=$arg ;;
                2) second=$arg ;;
                3) third=$arg ;;
                *) printf '%s: at most three directories\n%s\n' "$NAME" "$USAGE" >&2; exit 2 ;;
            esac ;;
    esac
done

need_docker() {
    command -v docker >/dev/null 2>&1 || { echo "$NAME: docker is not installed" >&2; exit 2; }
}

quote() {     # $1 as one shell word: in single quotes, each ' inside written as '\''
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

if [ "$count" -eq 1 ] && [ "$first" = down ]; then
    if [ "$protect" = 1 ]; then
        printf '%s: --protect-data is for starting; down only stops\n%s\n' "$NAME" "$USAGE" >&2
        exit 2
    fi
    need_docker
    # compose reads the whole file, and its three mounts are required variables; down mounts nothing, so any absolute
    # path satisfies them (the directories may be gone by now)
    status=0
    SEED_PACKS=/nonexistent/seed-packs SEED_CONFIG=/nonexistent/seed-config SEED_DATA=/nonexistent/seed-data \
        SEED_IMAGE=$IMAGE docker compose -f "$HERE/compose.yaml" down --remove-orphans || status=$?
    if [ "$status" -ne 0 ]; then
        echo "$NAME: docker compose down failed (exit code $status)" >&2
        exit "$status"
    fi
    echo "seed-server: stopped and removed (docker compose down)"
    exit 0
fi

PACKS=${first:-${SEED_PACKS:-}}
CONFIG=${second:-${SEED_CONFIG:-}}
DATA=${third:-${SEED_DATA:-}}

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

SEED_PACKS=$(cd "$PACKS" && pwd -P)
SEED_CONFIG=$(cd "$CONFIG" && pwd -P)
SEED_DATA=$(cd "$DATA" && pwd -P)

# DATA keeps the token: neither its group nor others may enter or read it. The group and other letters of `ls -ld`
# (r, w, x, or s and t, which include x) say whether they can; S and T alone do not let anyone in.
mode() {
    ls -ld "$1" | head -n 1 | cut -c1-10
}
open_to_others() {
    case $(printf '%s' "$1" | cut -c5-10) in
        *[rwxst]*) return 0 ;;
        *) return 1 ;;
    esac
}
fix="chmod 700 $(quote "$SEED_DATA")"
if open_to_others "$(mode "$SEED_DATA")"; then
    if [ "$protect" = 0 ]; then
        printf '%s: %s can be entered or read by its group or by others (%s), and the token is kept there; nothing was started.\n' \
            "$NAME" "$SEED_DATA" "$(mode "$SEED_DATA")" >&2
        printf 'Make it yours alone with this one command, or run again with --protect-data:\n  %s\n' "$fix" >&2
        exit 2
    fi
    chmod 700 "$SEED_DATA" || { echo "$NAME: $fix failed; nothing was started" >&2; exit 2; }
    if open_to_others "$(mode "$SEED_DATA")"; then
        echo "$NAME: $SEED_DATA is still open to others after $fix; nothing was started" >&2
        exit 2
    fi
    echo "$NAME: made $SEED_DATA yours alone: $fix"
fi
need_docker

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

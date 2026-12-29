#!/usr/bin/env sh
# Start the Seed server in Docker Desktop on macOS, or stop it.
#
#   server/run_mac.sh [--protect-data] PACKS CONFIG DATA     (or SEED_PACKS, SEED_CONFIG, SEED_DATA; arguments win)
#   server/run_mac.sh down                                   (stop and remove the container)
#   server/run_mac.sh --after-restore TIME [--restore-only] ...  |  --accept-pack-change ...   (options of this one start, see below)
#
# PACKS is the world-pack root (read only at /packs), CONFIG a directory that may hold server.json (read only at
# /config), DATA the one writable directory (/data: the token, later the saves). Each is given as an absolute path
# without a .. component, and all three must already exist: every missing or refused one is listed and nothing is
# started. A path holding a control character (U+0000 to U+001F, or U+007F), as given or in any component of what it
# resolves to (links followed), is refused without being shown: a line break there would not survive as one path, and
# none can be shown as it is. DATA may neither lie inside PACKS or CONFIG nor hold one of them (compared by what each
# directory and every directory above it is, its device and inode, never by how it is spelled: another mount of the
# same directory is that directory): through the writable /data the container could change what it may only read. DATA
# keeps the token, so it must be yours alone: a DATA that its group or others may enter or read (mode & 077), or whose
# mode ls -ld does not show as private, is refused with the one chmod that fixes it, and --protect-data runs that
# chmod first (after every check above), on the directory that was looked at: in a subshell whose working directory it
# is, its device and inode checked, and only while its name still leads to it (a link or another directory put in its
# place meanwhile is neither changed nor started, and is reported). DATA/secrets must be a directory and its token a
# regular file, neither a link: anything else there (a link to anywhere, a FIFO, a device, a directory) is refused
# with the command that deletes it (DATA/secrets, or the token alone when that is what is odd) before anything about
# them is looked at, --protect-data included. On
# macOS an access control list on DATA, which the mode does not show, is refused as well, and --protect-data removes
# it (chmod -N) with the same care; one on DATA/secrets, or on anything in it, is never repaired, --protect-data included: it is
# refused with the command that deletes it. The image is built from this checkout when it is not there yet
# (SEED_IMAGE names it; the tag is the version: an update to another version is built, one that is there is not built
# again), the container runs as you (so the token is yours to read), or as SEED_UID:SEED_GID when they
# are given, and never as root: run as root, the script needs SEED_UID and SEED_GID, neither 0 (each 1 to 2147483647
# in ASCII digits without a leading zero, the largest Docker takes; anything else is refused with the port, before
# anything is looked at). It is published on 127.0.0.1:SEED_PORT (default 8765; 1 to 65535 in ASCII digits without a
# leading zero, anything else is refused before anything is looked at); once it is healthy the token's fingerprint is
# printed with where to read the token itself, and otherwise where its log is, nothing of the token (it may have
# refused one others could read, which must never be used again). The fingerprint is printed only for a token file
# that holds the token alone, as the server takes it (32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it, not even
# a line end), so it is always the one the server's log shows; any other file is the script's failure, with nothing of
# it shown. The token is read once, 257 bytes at most, and the fingerprint is of that one read; it is read from the
# file itself (the container writes there and may have put anything in its place): DATA/secrets must be a directory
# and the token a regular file, neither a link, and the read runs in the secrets directory that was looked at, through
# one open file whose device and inode are those of the token that was looked at, so nothing a link leads to is ever
# read, hashed or shown. Every docker compose call names the bundle's compose.env as its env file, so a .env beside
# compose.yaml is never read (it could set the user to root or rename the project). `down` runs docker compose down
# --remove-orphans: it needs none of the three directories, which may be gone by then.
#
# SEED_ERASURE, when it is set, is the directory of the erasure log (play.erasure_log: the record of every deletion and
# character reset, which must lie outside DATA and its backups, RFC-0004 §2.5), mounted writable at /erasure through
# compose.erasure.yaml, which the start then hands compose after compose.yaml; unset or empty, nothing of it is looked
# at and the start is what it is without it. It is checked as DATA is: an existing directory given as an absolute path
# without a .. component or a control character (in what it resolves to as well), listed with the other mounts when it
# is missing or refused. It may neither lie inside DATA nor hold it (the same directory counts), nor overlap PACKS or
# CONFIG (a writable mount inside a read-only one, or holding one), compared by device and inode as above. It must be
# owned by the user the container runs as (the server writes the log there), and be yours alone as DATA must: one its
# group or others may enter or read is refused with the chmod that fixes it, and --protect-data runs that chmod (after
# every check), on the directory that was looked at, with the same care as for DATA.
#
# --after-restore TIME (a manual rollback: when the backup put back began, RFC 3339) and --accept-pack-change (the world
# pack changed since the world was saved) are the server's own options, for one start alone. The container is started
# with them through compose.options.yaml; once it is healthy, so that what they ask is done, it is started again without
# them: a container left with one would carry it out once more at every restart. One that does not become healthy is
# left as it is for its log to be read; when that is put right, give the same command again: a restore that was done
# (the log says "after a rollback: ...") is not done a second time, so nothing players did since is lost to it.
# --restore-only, with --after-restore: that is done in a container of its own that listens nowhere and is gone after;
# exit code 0 once all of it is done. Nobody plays before the data was looked over; then start as ever, without either.
set -eu
unset CDPATH     # every cd below goes where it says: a CDPATH would send a relative one elsewhere and print where it went
HERE=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(dirname "$HERE")
NAME=run_mac.sh
IMAGE=${SEED_IMAGE:-the-seed/seed-server:0.2.0}
ENV_FILE="$HERE/compose.env"     # the only env file compose reads: never a .env beside compose.yaml
USAGE="usage: $NAME [--protect-data] [--after-restore TIME [--restore-only]] [--accept-pack-change] PACKS CONFIG DATA | $NAME down"
NL='
'

protect=0
once=           # the server's options for this one start
only=0          # --restore-only: do what --after-restore asks and serve nobody
expects=0       # the next argument is the TIME of --after-restore
count=0
first=
second=
third=
after_restore() {     # after_restore TIME: characters of an RFC 3339 time alone (they become words of a command); whether
                      # it is one, the server says
    case $1 in
        ''|*[!0-9TtZz:.+-]*)
            printf '%s: --after-restore needs the time the backup began (RFC 3339, as 2026-12-20T03:00:00Z); nothing was started.\n%s\n' \
                "$NAME" "$USAGE" >&2
            exit 2 ;;
    esac
    once="$once --after-restore $1"
}
for arg in "$@"; do
    if [ "$expects" = 1 ]; then
        expects=0
        after_restore "$arg"
        continue
    fi
    case $arg in
        --protect-data) protect=1 ;;
        --after-restore) expects=1 ;;
        --after-restore=*) after_restore "${arg#*=}" ;;
        --restore-only) only=1 ;;
        --accept-pack-change) once="$once --accept-pack-change" ;;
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
if [ "$expects" = 1 ]; then
    after_restore ""
fi
once=${once# }
if [ "$only" = 1 ]; then
    case " $once " in
        *" --after-restore "*) once="$once --restore-only" ;;
        *)
            printf '%s: --restore-only does what --after-restore TIME asks and ends: give it the time too; nothing was started.\n%s\n' \
                "$NAME" "$USAGE" >&2
            exit 2 ;;
    esac
fi

has_control() {     # has_control TEXT: TEXT holds a control character (U+0000 to U+001F, or U+007F); one tr cannot
                    # read through counts as one
    [ "$(printf '%sx' "$1" | LC_ALL=C tr -d '\000-\037\177')" != "$1x" ]
}

need_docker() {
    command -v docker >/dev/null 2>&1 || { echo "$NAME: docker is not installed" >&2; exit 2; }
}

quote() {     # $1 as one shell word: in single quotes, where nothing is expanded, each ' inside written as '\''; every path of
              # a command that is printed for somebody to paste goes through here (in bytes: a name may be no valid text)
    printf "'%s'" "$(printf '%s' "$1" | LC_ALL=C sed "s/'/'\\\\''/g")"
}

say() {     # one line as it is: an echo may read \t or \c in a path as something else
    printf '%s\n' "$1"
}
shown=       # the id of the container whose log is to be read, once there is one (`start`)
logs() {     # the command that shows the server's log. By the container's id it needs nothing of this script's environment;
             # compose reads its whole file first, and refuses it in a window where the three mounts are not set
    case $shown in
        ''|*[!0-9A-Za-z]*)
            printf 'docker compose -f %s --env-file %s logs (no container of it was found; in another window set SEED_PACKS, SEED_CONFIG and SEED_DATA first, to any absolute path: compose only wants them set)' \
                "$(quote "$HERE/compose.yaml")" "$(quote "$ENV_FILE")" ;;
        *) printf 'docker logs %s' "$shown" ;;
    esac
}

if [ "$count" -eq 1 ] && [ "$first" = down ]; then
    if [ "$protect" = 1 ]; then
        printf '%s: --protect-data is for starting; down only stops\n%s\n' "$NAME" "$USAGE" >&2
        exit 2
    fi
    if [ -n "$once" ]; then
        printf '%s: %s is for starting; down only stops\n%s\n' "$NAME" "${once%% *}" "$USAGE" >&2
        exit 2
    fi
    need_docker
    # compose reads the whole file, and its three mounts are required variables; down mounts nothing, so any absolute
    # path satisfies them (the directories may be gone by now), and it publishes nothing, so the port is a placeholder
    # too (one the environment holds may not be a port at all)
    status=0
    SEED_PACKS=/nonexistent/seed-packs SEED_CONFIG=/nonexistent/seed-config SEED_DATA=/nonexistent/seed-data \
        SEED_PORT=8765 SEED_IMAGE=$IMAGE docker compose -f "$HERE/compose.yaml" --env-file "$ENV_FILE" down \
        --remove-orphans || status=$?
    if [ "$status" -ne 0 ]; then
        echo "$NAME: docker compose down failed (exit code $status)" >&2
        exit "$status"
    fi
    echo "seed-server: stopped and removed (docker compose down)"
    exit 0
fi

# The port the server is published on, 127.0.0.1:PORT: 1 to 65535 in ASCII digits without a leading zero, 8765 when
# SEED_PORT is unset or empty. Anything else is refused before anything is looked at or changed: compose would refuse
# some only after the data directory was changed, and take others for another port (0 for any free one, 080 for 80).
port=${SEED_PORT:-8765}
case $port in
    *[!0123456789]*|0*|??????*) port_ok=0 ;;
    *) if [ "$port" -le 65535 ]; then port_ok=1; else port_ok=0; fi ;;
esac
if [ "$port_ok" = 0 ]; then
    if has_control "$port"; then
        printf '%s: SEED_PORT must be a port number from 1 to 65535 (ASCII digits, no leading zero); the value holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F) and is not shown; nothing was started.\n' \
            "$NAME" >&2
    else
        printf '%s: SEED_PORT must be a port number from 1 to 65535 (ASCII digits, no leading zero), not '"'"'%s'"'"'; nothing was started.\n' \
            "$NAME" "$port" >&2
    fi
    exit 2
fi

# The container never runs as root: as SEED_UID:SEED_GID when they are given, otherwise as you, and then you may not be
# root. Each is 1 to 2147483647 in ASCII digits without a leading zero (0 is root, and Docker takes no larger one),
# checked here with the port, before anything is looked at or changed: Docker would refuse a larger one only once the
# data directory had been changed.
uid=${SEED_UID:-}
gid=${SEED_GID:-}
if [ -z "$uid" ] && [ -z "$gid" ] && [ "$(id -u)" = 0 ]; then
    printf '%s: you are root, and the container never runs as root: set SEED_UID and SEED_GID to the user and group it runs as (not 0; the owner of the data directory, who can write there); nothing was started.\n' \
        "$NAME" >&2
    exit 2
fi
uid=${uid:-$(id -u)}
gid=${gid:-$(id -g)}
for pair in "SEED_UID=$uid" "SEED_GID=$gid"; do
    value=${pair#*=}
    case $value in
        ''|*[!0123456789]*|0*|???????????*) id_ok=0 ;;
        ??????????) if [ "$value" -le 2147483647 ]; then id_ok=1; else id_ok=0; fi ;;
        *) id_ok=1 ;;
    esac
    if [ "$id_ok" = 0 ]; then
        if has_control "$value"; then
            printf '%s: %s must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root); the value holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F) and is not shown; nothing was started.\n' \
                "$NAME" "${pair%%=*}" >&2
        else
            printf '%s: %s must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root), not '"'"'%s'"'"'; nothing was started.\n' \
                "$NAME" "${pair%%=*}" "$value" >&2
        fi
        exit 2
    fi
done

PACKS=${first:-${SEED_PACKS:-}}
CONFIG=${second:-${SEED_CONFIG:-}}
DATA=${third:-${SEED_DATA:-}}
ERASURE=${SEED_ERASURE:-}       # optional: the erasure log's directory (compose.erasure.yaml)

missing=""
refused=""
check() {     # check LABEL VALUE VARIABLE
    if [ -z "$2" ]; then
        missing="${missing}  $1: not given (argument or $3)
"
        return 0
    fi
    if has_control "$2"; then      # before anything of the path is shown
        refused="${refused}  $1: the path holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F)
"
        return 0
    fi
    case $2 in
        /*) ;;
        *)
            refused="${refused}  $1: $2 is not an absolute path
"
            return 0 ;;
    esac
    case "$2/" in
        */../*)
            refused="${refused}  $1: $2 has a .. component
"
            return 0 ;;
    esac
    if [ ! -d "$2" ]; then
        missing="${missing}  $1: $2 is not an existing directory
"
    fi
}
check packs "$PACKS" SEED_PACKS
check config "$CONFIG" SEED_CONFIG
check data "$DATA" SEED_DATA
if [ -n "$ERASURE" ]; then
    check erasure "$ERASURE" SEED_ERASURE
fi
if [ -n "$refused" ]; then
    printf '%s: these mount sources are refused (each must be an absolute path without .. or a control character); nothing was started:\n%s' \
        "$NAME" "$refused" >&2
fi
if [ -n "$missing" ]; then
    printf '%s: these mount sources are missing; nothing was started:\n%s' "$NAME" "$missing" >&2
fi
if [ -n "$refused$missing" ]; then
    exit 2
fi

# The physical path of each, with an x after it so that $(...) keeps a line feed at its end rather than dropping
# it (the newline pwd ends its line with is taken off after the x); what is checked below is every component
# of what each directory resolves to (links followed): a control character there is refused as in the path given.
physical() {     # physical DIR
    cd "$1" && pwd -P && printf x
}
SEED_PACKS=$(physical "$PACKS")
SEED_PACKS=${SEED_PACKS%x}
SEED_PACKS=${SEED_PACKS%"$NL"}
SEED_CONFIG=$(physical "$CONFIG")
SEED_CONFIG=${SEED_CONFIG%x}
SEED_CONFIG=${SEED_CONFIG%"$NL"}
SEED_DATA=$(physical "$DATA")
SEED_DATA=${SEED_DATA%x}
SEED_DATA=${SEED_DATA%"$NL"}
SEED_ERASURE=
if [ -n "$ERASURE" ]; then
    SEED_ERASURE=$(physical "$ERASURE")
    SEED_ERASURE=${SEED_ERASURE%x}
    SEED_ERASURE=${SEED_ERASURE%"$NL"}
fi
for pair in "packs=$SEED_PACKS" "config=$SEED_CONFIG" "data=$SEED_DATA" "erasure=$SEED_ERASURE"; do
    if has_control "${pair#*=}"; then       # nothing is passed on with one in it, nor cut back to a sibling
        printf '%s: the resolved %s directory holds a control character (a line break, a tab or another of U+0000 to U+001F, or U+007F), which no mount path may hold; nothing was started.\n' \
            "$NAME" "${pair%%=*}" >&2
        exit 2
    fi
done

# DATA is the one writable mount: it may neither lie inside a read-only one nor hold one, or the container could change
# the packs or the configuration through /data. Directories are compared by what they are, never by how they are
# spelled: the device and inode of each (stat, links followed) and of every directory above it. Another mount of the
# same directory, or of one above it (a bind mount), is that directory still.
if stat -L -c '%d:%i' / >/dev/null 2>&1; then
    identity() { stat -L -c '%d:%i' "$1"; }     # GNU stat
    links() { stat -c '%h' "$1"; }
    owner() { stat -L -c '%u' "$1"; }          # the user id of its owner
    itself() { stat -c '%d:%i' "$1"; }          # of what the path names itself: a link there is not followed
    opened() { stat -c '%d:%i' -; }             # of what standard input is open on
else
    identity() { stat -L -f '%d:%i' "$1"; }     # BSD stat (macOS)
    links() { stat -f '%l' "$1"; }
    owner() { stat -L -f '%u' "$1"; }
    itself() { stat -f '%d:%i' "$1"; }
    opened() { stat -f '%d:%i'; }               # no operand: standard input
fi
chain() {     # chain DIR: the identity of DIR and of every directory above it, one a line; fails when one cannot be read
    d=$1
    while :; do
        id=$(identity "$d" 2>/dev/null) || return 1
        case $id in ''|*[!0-9:]*) return 1 ;; esac
        printf '%s\n' "$id"
        [ "$d" = / ] && return 0
        d=$(dirname "$d")
    done
}
for dir in "$SEED_DATA" "$SEED_PACKS" "$SEED_CONFIG" ${SEED_ERASURE:+"$SEED_ERASURE"}; do
    if ! chain "$dir" >/dev/null; then
        printf '%s: what %s is (its device and inode, or those of a directory above it) cannot be read, so it cannot be compared with the other mounts; nothing was started.\n' \
            "$NAME" "$dir" >&2
        exit 2
    fi
done
data_chain=$(chain "$SEED_DATA")
data_id=${data_chain%%"$NL"*}     # the first line: what the data directory itself is
within() {    # within CHAIN ID: ID is one of the identities of CHAIN (the directory itself or one above it)
    case "$NL$1$NL" in
        *"$NL$2$NL"*) return 0 ;;
        *) return 1 ;;
    esac
}
overlap=0
for label in packs config; do
    if [ "$label" = packs ]; then other=$SEED_PACKS; else other=$SEED_CONFIG; fi
    other_chain=$(chain "$other")
    other_id=${other_chain%%"$NL"*}
    if within "$data_chain" "$other_id" || within "$other_chain" "$data_id"; then
        printf '%s: the data directory %s and the %s directory %s overlap: the writable mount may neither lie inside a read-only one nor hold one; nothing was started.\n' \
            "$NAME" "$SEED_DATA" "$label" "$other" >&2
        overlap=1
    fi
done
# The erasure log's directory is writable too, and it must lie outside DATA and its backups (RFC-0004 §2.5): it may
# neither lie inside DATA nor hold it, nor lie inside a read-only mount or hold one, compared the same way.
erasure_id=
if [ -n "$SEED_ERASURE" ]; then
    erasure_chain=$(chain "$SEED_ERASURE")
    erasure_id=${erasure_chain%%"$NL"*}
    if within "$erasure_chain" "$data_id" || within "$data_chain" "$erasure_id"; then
        printf '%s: the erasure-log directory %s and the data directory %s overlap: the erasure log must lie outside the data directory and its backups, so neither may hold the other; nothing was started.\n' \
            "$NAME" "$SEED_ERASURE" "$SEED_DATA" >&2
        overlap=1
    fi
    for label in packs config; do
        if [ "$label" = packs ]; then other=$SEED_PACKS; else other=$SEED_CONFIG; fi
        other_chain=$(chain "$other")
        other_id=${other_chain%%"$NL"*}
        if within "$erasure_chain" "$other_id" || within "$other_chain" "$erasure_id"; then
            printf '%s: the erasure-log directory %s and the %s directory %s overlap: a writable mount may neither lie inside a read-only one nor hold one; nothing was started.\n' \
                "$NAME" "$SEED_ERASURE" "$label" "$other" >&2
            overlap=1
        fi
    done
fi
if [ "$overlap" = 1 ]; then
    exit 2
fi
# The server writes the erasure log as the container's user: its directory must be that user's (refused before
# anything is changed, --protect-data included, which never changes an owner).
if [ -n "$SEED_ERASURE" ]; then
    found=$(owner "$SEED_ERASURE" 2>/dev/null) || found=
    case $found in
        ''|*[!0-9]*)
            printf '%s: the owner of the erasure-log directory %s cannot be read; nothing was started.\n' \
                "$NAME" "$SEED_ERASURE" >&2
            exit 2 ;;
    esac
    if [ "$found" != "$uid" ]; then
        printf '%s: the erasure-log directory %s is owned by user %s, not by the user the container runs as (%s), who writes the erasure log there; nothing was started.\n' \
            "$NAME" "$SEED_ERASURE" "$found" "$uid" >&2
        printf 'Make it theirs with this command (as root when it is not yours), then make it theirs alone (chmod 700):\n  chown %s:%s %s\n' \
            "$uid" "$gid" "$(quote "$SEED_ERASURE")" >&2
        exit 2
    fi
fi

# DATA keeps the token: neither its group nor others may enter or read it. Only a mode that `ls -ld` shows as private
# counts as private: a directory's, whose group and other letters are each - but for S and T (set-group-ID and sticky
# without x), which let no one in. Anything else counts as open to others: an ls that fails or shows nothing, a mode
# it could not read (d?????????), anything that is not a directory's mode.
mode() {     # mode DIR: the ten letters of DIR's mode as `ls -ld` shows them, or nothing when it shows none
    line=$(ls -ld "$1" 2>/dev/null) || return 0
    line=${line%%"$NL"*}
    rest=${line#??????????}
    printf '%s' "${line%"$rest"}"
}
open_to_others() {     # open_to_others MODE: MODE is anything but a private directory's
    case $1 in
        d???--[-S]--[-T]) return 1 ;;
        *) return 0 ;;
    esac
}
# macOS lets an access control list give others what the mode does not, and the mode does not show it: `ls -le` lists
# its entries after the file's own line, read here by the script itself. An entry that allows anything counts (a deny
# entry lets no one in, as the "everyone deny delete" of a home folder's own folders), and so does a list that cannot
# be read. Where ls has no -e
# (not macOS) there is none to read, and the mode says it all.
if ls -lde / >/dev/null 2>&1; then
    has_acl() {     # has_acl PATH: an entry of PATH's own access control list allows something, or none can be read
        entries=$(ls -lde "$1" 2>/dev/null) || return 0
        case $entries in
            '') return 0 ;;                             # nothing at all: not judged, so it counts
            *"$NL"*) entries=${entries#*"$NL"} ;;       # the entries: what follows the file's own line
            *) return 1 ;;                              # the file's own line alone: no list
        esac
        case $entries in
            *' allow '*) return 0 ;;
            *) return 1 ;;
        esac
    }
else
    has_acl() {     # has_acl PATH
        return 1
    }
fi
# The secrets directory and its token are looked at as themselves, before anything else about them: one that is a link
# (to anywhere), or no directory, no regular file (a FIFO, a device, a directory), is never followed, opened, judged or
# repaired, --protect-data included: what a link leads to may be anything of this host. The one that is odd is refused
# with the command that deletes it, the token file alone when it is the token that is odd; the next start makes a new
# token, yours alone.
secrets="$SEED_DATA/secrets"
# What the token is not alone in the secrets directory since 0.2.0: play_key, and with the play API discord_client_secret,
# discord_bot_token and the support persona. say_token_removed PATH is printed when the token file alone is what must go
# (the rest stays); say_secrets_removed PATH when the directory itself must go (the others go with it: put them back, and
# rotate the Discord secrets, for others may have read them).
say_token_removed() {
    printf 'Delete the token file with this command; a new token, yours alone, is made on the next start, and the rest of the secrets directory (play_key, the Discord secrets, the support persona) is not exposed and stays:\n  rm -rf %s\n' \
        "$(quote "$1")"
}
say_file_removed() {     # of any other file there
    printf 'Delete %s with this command, and put what it held back as a new file (copied, never moved: what is moved keeps its access control list). play_key is made anew by the next start, without revoking existing sessions; a Discord client secret or bot token that others could read is to be rotated at Discord first:\n  rm -rf %s\n' \
        "$1" "$(quote "$1")"
}
say_secrets_removed() {
    printf 'Delete the secrets directory with this command; the next start makes a new token and a new play_key. It also holds the Discord secrets (discord_client_secret, discord_bot_token) and the support persona: put those back (or give the Discord secrets in the environment) before starting with the play API, and rotate the Discord client secret and bot token at Discord if others could read them:\n  rm -rf %s\n' \
        "$(quote "$1")"
}
odd=
if [ -L "$secrets" ] || { [ -e "$secrets" ] && [ ! -d "$secrets" ]; }; then
    odd="$secrets is not a directory of its own (it is a link, or no directory at all)"
elif [ -L "$secrets/token" ] || { [ -e "$secrets/token" ] && [ ! -f "$secrets/token" ]; }; then
    odd="$secrets/token is not a file of its own (it is a link, a FIFO, a device or a directory)"
fi
if [ -n "$odd" ]; then
    printf '%s: %s: what it leads to or holds is neither looked at nor used; nothing was started.\n' "$NAME" "$odd" >&2
    if [ -L "$secrets" ] || { [ -e "$secrets" ] && [ ! -d "$secrets" ]; }; then
        say_secrets_removed "$secrets" >&2
    else
        say_token_removed "$secrets/token" >&2
    fi
    exit 2
fi
# A secrets directory that an access control list may open to others, or anything in it (the token, play_key, the Discord
# secrets, the support persona, whatever else was put there: a file that is moved in keeps the list it had), is never
# repaired, --protect-data included: what it holds may be known to them already. Every one of them is named, each with the
# command that deletes it.
exposed=0
exposed_token=0
say_exposed() {     # say_exposed PATH WHAT
    printf '%s: %s has an access control list that may let others read or change it, so %s may be known to them already; nothing was started.\n' \
        "$NAME" "$1" "$2" >&2
}
look_below() {     # look_below DIR: everything DIR holds, whatever its name, and what that holds; a link itself, never what it leads to
    if [ ! -x "$1" ] || ! ls "$1" >/dev/null 2>&1; then      # (the patterns below would find nothing, as in an empty one)
        printf '%s: what %s holds cannot be listed, so who may read it is not known: it must be a directory you may read and enter (chmod 700 %s, by whoever owns it); nothing was started.\n' \
            "$NAME" "$1" "$(quote "$1")" >&2
        exit 2
    fi
    for held in "$1"/* "$1"/.[!.]* "$1"/..?*; do
        if [ ! -e "$held" ] && [ ! -L "$held" ]; then continue; fi        # (a pattern that nothing matched)
        if has_control "$held"; then
            printf '%s: %s holds something whose name holds a control character, which is not shown: it is none of the server'"'"'s; take it away. Nothing was started.\n' \
                "$NAME" "$1" >&2
            exit 2
        fi
        if has_acl "$held"; then
            exposed=$((exposed + 1))
            if [ "$held" = "$secrets/token" ]; then
                exposed_token=1
                say_exposed "$held" "the token"
            else
                say_exposed "$held" "what it holds"
                say_file_removed "$held" >&2
            fi
        fi
        if [ -d "$held" ] && [ ! -L "$held" ]; then look_below "$held"; fi
    done
}
if [ -e "$secrets" ] && has_acl "$secrets"; then
    say_exposed "$secrets" "the token"
    say_secrets_removed "$secrets" >&2
    exposed=1
elif [ -e "$secrets" ]; then
    look_below "$secrets"
    if [ "$exposed_token" = 1 ] && [ "$exposed" = 1 ]; then
        say_token_removed "$secrets/token" >&2
    elif [ "$exposed_token" = 1 ]; then
        printf 'Delete the token file with this command; a new token, yours alone, is made on the next start:\n  rm -rf %s\n' "$(quote "$secrets/token")" >&2
    fi
fi
if [ "$exposed" != 0 ]; then
    printf 'A secrets directory, or anything in it, that lets others in is never repaired or used again, --protect-data included.\n' >&2
    exit 2
fi
# make_private DIR ID WHAT: DIR (whose device and inode are ID, as compared with the other mounts) is yours alone, or
# with --protect-data is made so, by itself; otherwise nothing is started. WHAT is what is kept there.
make_private() {
    private=$1
    private_id=$2
    kept=$3
    fix="chmod 700 $(quote "$private")"
    acl=0
    if has_acl "$private"; then
        acl=1
        fix="chmod -N $(quote "$private") && $fix"
    fi
    shown=$(mode "$private")
    if [ "$acl" = 1 ] || open_to_others "$shown"; then
        if [ "$protect" = 0 ]; then
            if [ "$acl" = 1 ]; then
                printf '%s: %s has an access control list that may let others in whatever its mode says, and %s is kept there; nothing was started.\n' \
                    "$NAME" "$private" "$kept" >&2
            else
                case $shown in
                    d?????????)
                        printf '%s: %s can be entered or read by its group or by others (%s), and %s is kept there; nothing was started.\n' \
                            "$NAME" "$private" "$shown" "$kept" >&2 ;;
                    *)
                        printf '%s: the mode of %s cannot be read (ls -ld shows none), so it counts as open to its group and others, and %s is kept there; nothing was started.\n' \
                            "$NAME" "$private" "$kept" >&2 ;;
                esac
            fi
            printf 'Make it yours alone with this one command, or run again with --protect-data:\n  %s\n' "$fix" >&2
            exit 2
        fi
        # The change is made to the directory that was looked at, by itself, never by its name again: in a subshell
        # whose working directory it is (its device and inode those compared with the other mounts), on `.`; and its
        # name must still lead to it afterwards, since the name is what is mounted.
        made=$(
            cd "$private" 2>/dev/null || { echo changed; exit 0; }
            [ "$(identity . 2>/dev/null)" = "$private_id" ] || { echo changed; exit 0; }
            if [ "$acl" = 1 ]; then
                chmod -N . || { echo failed; exit 0; }
            fi
            chmod 700 . || { echo failed; exit 0; }
            if has_acl . || open_to_others "$(mode .)"; then
                echo open
                exit 0
            fi
            echo made
        )
        if [ "$made" = made ] && [ "$(identity "$private" 2>/dev/null)" != "$private_id" ]; then
            made=changed
        fi
        case $made in
            made) say "$NAME: made $private yours alone: $fix" ;;
            changed)
                say "$NAME: $private changed while it was being made yours alone (it is not the directory that was looked at); nothing was started" >&2
                exit 2 ;;
            open)
                say "$NAME: $private is still open to others after $fix; nothing was started" >&2
                exit 2 ;;
            *)
                say "$NAME: $fix failed; nothing was started" >&2
                exit 2 ;;
        esac
    fi
}
# The log may have any name. Inspect existing files, never repair them.
check_erasure() (
    [ -n "$SEED_ERASURE" ] || exit 0
    refuse() {
        say "$NAME: $1 is not safe for the erasure log ($2); nothing was started" >&2
        exit 2
    }
    parent=$SEED_ERASURE
    while [ "$parent" != / ]; do
        parent=$(dirname "$parent")
        case $(owner "$parent") in
            0|"$uid") ;;
            *) refuse "$parent" "not owned by root or the server user" ;;
        esac
        case $(mode "$parent") in
            d???[r-]-[xsS-][r-]-[x-]|d????????[tT]) ;;
            *) refuse "$parent" "others may replace a directory" ;;
        esac
        if has_acl "$parent"; then refuse "$parent" "an access list may allow changes"; fi
    done
    cd "$SEED_ERASURE" && [ "$(identity .)" = "$erasure_id" ] && [ "$(owner .)" = "$uid" ] ||
        refuse "$SEED_ERASURE" "changed or cannot be listed"
    if [ "$1" = start ] && { has_acl . || open_to_others "$(mode .)"; }; then
        refuse "$SEED_ERASURE" "no longer a private directory"
    fi
    check_entries() (
        ls "$1" >/dev/null || refuse "$1" "cannot be listed"
        for file in "$1"/* "$1"/.[!.]* "$1"/..?*; do
            if [ ! -e "$file" ] && [ ! -L "$file" ]; then continue; fi
            if has_control "$file"; then refuse "$SEED_ERASURE" "control character in a name"; fi
            if [ -L "$file" ] || [ "$(owner "$file")" != "$uid" ] || has_acl "$file"; then
                refuse "$SEED_ERASURE/${file#./}" "expected a private entry owned by the server user"
            fi
            shown=$(mode "$file")
            case $shown in
                d*) if open_to_others "$shown"; then refuse "$file" "not a private directory"; fi
                    check_entries "$file" || exit 2 ;;
                -???--[xsS-]--[xtT-]) [ "$(links "$file")" = 1 ] || refuse "$file" "more than one name" ;;
                *) refuse "$SEED_ERASURE/${file#./}" "not a private directory or regular file" ;;
            esac
        done
    )
    check_entries .
)
check_erasure before-protection
make_private "$SEED_DATA" "$data_id" "the token"
if [ -n "$SEED_ERASURE" ]; then
    make_private "$SEED_ERASURE" "$erasure_id" "the erasure log"
fi
need_docker

SEED_UID=$uid
SEED_GID=$gid
SEED_PORT=$port
SEED_IMAGE=$IMAGE
export SEED_PACKS SEED_CONFIG SEED_DATA SEED_UID SEED_GID SEED_PORT SEED_IMAGE
# The compose files: compose.yaml, and compose.erasure.yaml after it only when the erasure log's directory is given (it
# adds the /erasure mount); without it the start is what it is without the erasure log's mount.
set -- -f "$HERE/compose.yaml"
if [ -n "$SEED_ERASURE" ]; then
    SEED_ERASURE_CHECKED=/erasure      # its owner and who else may use it were looked at above: the server need not. The path
                                       # is where compose.erasure.yaml mounts it: of no other directory was anything looked at
    export SEED_ERASURE SEED_ERASURE_CHECKED
    set -- "$@" -f "$HERE/compose.erasure.yaml"
fi

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    docker build -f "$HERE/Dockerfile" -t "$IMAGE" "$REPO"
fi
start() {     # start -f FILE...: start the container with these compose files; status is what became of it
    check_erasure start
    docker compose "$@" --env-file "$ENV_FILE" up -d
    container=$(docker compose "$@" --env-file "$ENV_FILE" ps -q seed-server)
    shown=$container
    if [ -z "$shown" ]; then      # a server that refused to start has ended, and why is in its log all the same
        shown=$(docker compose "$@" --env-file "$ENV_FILE" ps -a -q seed-server 2>/dev/null) || shown=
    fi
    shown=${shown%%"$NL"*}
    status=starting
    tries=0
    while [ "$tries" -lt 90 ]; do
        status=$(docker inspect --format '{{.State.Health.Status}}' "$container" 2>/dev/null || echo gone)
        case "$status" in healthy|unhealthy|gone) break ;; esac
        tries=$((tries + 1))
        sleep 1
    done
}
if [ -n "$once" ]; then
    SEED_SERVER_OPTIONS=$once
    export SEED_SERVER_OPTIONS
fi
if [ "$only" = 1 ]; then
    # a container of its own, removed when it ends: compose run publishes no port, and the server listens on none
    check_erasure start
    if docker compose "$@" -f "$HERE/compose.options.yaml" --env-file "$ENV_FILE" run --rm -T seed-server; then
        echo "seed-server: the restore is done, and nobody was served; look the data over, then start it without --after-restore and --restore-only"
        exit 0
    fi
    echo "seed-server: the restore is not done; what is above says why. Put it right and give the same command again (the server refuses to start in any other way until it is done)" >&2
    exit 1
fi
if [ -n "$once" ]; then
    start "$@" -f "$HERE/compose.options.yaml"
    if [ "$status" != healthy ]; then
        echo "seed-server: $status, started with $once" >&2
        say "the server did not become healthy, so it was not started without the option; see its log: $(logs); then give the same command again (a restore its log says was done is not done twice)" >&2
        exit 1
    fi
    echo "seed-server: healthy, what $once asks is done; starting it again without"
    echo "seed-server: should this be interrupted now, the container left still has $once: never restart that one by hand (it would do it once more), run this command again without the option"
fi
start "$@"
# The token is read once, from the file itself, and that one read is what is judged and hashed. Once the server is up
# the container may have put anything in place of the secrets directory or of the token (it writes there): a link may
# lead to a file of this host, and a FIFO would hold the read forever. So the secrets directory must be a directory and
# the token a regular file, neither of them a link; the read runs in the secrets directory that was looked at (its
# device and inode checked), through one open file whose device and inode are those of the token that was looked at,
# and takes 257 bytes at most, each byte that is no token character read as a dot. Whatever is put in their place
# meanwhile is never read.
read_token() {     # read_token DIR: "token:" and what was read of DIR/token, or absent, unreadable, odd or changed
    seen_dir=$(itself "$1" 2>/dev/null) || { echo changed; return 0; }
    (
        cd "$1" 2>/dev/null || { if [ ! -x "$1" ]; then echo unreadable; else echo changed; fi; exit 0; }
        [ "$(identity . 2>/dev/null)" = "$seen_dir" ] || { echo changed; exit 0; }
        if [ ! -e token ] && [ ! -L token ]; then echo absent; exit 0; fi
        if [ -L token ] || [ ! -f token ]; then echo odd; exit 0; fi
        [ -r token ] || { echo unreadable; exit 0; }
        seen=$(itself token 2>/dev/null) || { echo changed; exit 0; }
        exec < token
        [ "$(opened 2>/dev/null)" = "$seen" ] || { echo changed; exit 0; }
        printf 'token:'
        head -c 257 | LC_ALL=C tr -c 'A-Za-z0-9_-' '.'
    )
}
# The token alone, as the server takes it: 32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it, not even a line end
# (the server refuses anything else). Only such a file's fingerprint is shown, and it is then the one the server's log
# shows.
is_token() {     # is_token TEXT: TEXT, as read_token read it (a byte that is no token character as a dot), is a token
    case $1 in *.*) return 1 ;; esac
    [ "${#1}" -ge 32 ] && [ "${#1}" -le 256 ]
}
token="$secrets/token"
echo "seed-server: $status, MCP at http://127.0.0.1:$SEED_PORT/mcp"
if [ "$status" != healthy ]; then
    # it may have refused its token (one others could read must never be used again): nothing of the token is shown
    say "the server did not become healthy; see its log: $(logs)" >&2
    exit 1
fi
if [ -L "$secrets" ] || { [ -e "$secrets" ] && [ ! -d "$secrets" ]; }; then
    got=odd-secrets
elif [ ! -e "$secrets" ]; then
    got=absent
else
    got=$(read_token "$secrets") || got=changed
fi
case $got in
    token:*)
        got=${got#token:}
        if ! is_token "$got"; then
            printf '%s: %s holds no usable token (the token alone: 32 to 256 of A-Z, a-z, 0-9, _ and -, with nothing around it, not even a line end), so nothing of it is shown: remove the token file (the rest of the secrets directory stays), then stop the server (%s down) and start it again, and it makes a new one\n' \
                "$NAME" "$token" "$NAME" >&2
            exit 1
        fi
        echo "token fingerprint: $(printf '%s' "$got" | shasum -a 256 | cut -c1-8) (the server's log shows the same)"
        say "the token itself is in $token: read it there and send it as the header 'Authorization: Bearer <token>'" ;;
    absent)
        say "the token is not there yet; see: $(logs)" >&2 ;;
    unreadable)
        echo "the token is there but belongs to the container's user; read it as that user or with sudo" >&2 ;;
    odd-secrets)
        printf '%s: %s is not a directory of its own (it is a link, or no directory at all), so nothing of it is read or shown: stop the server (%s down) first.\n' \
            "$NAME" "$secrets" "$NAME" >&2
        say_secrets_removed "$secrets" >&2
        exit 1 ;;
    odd)
        printf '%s: %s is not a file of its own (it is a link, a FIFO, a device or a directory), so nothing of it is read or shown: stop the server (%s down) first.\n' \
            "$NAME" "$token" "$NAME" >&2
        say_token_removed "$token" >&2
        exit 1 ;;
    *)
        printf '%s: %s or the token in it changed while the token was read (it is not what was looked at), so nothing of it is read or shown: stop the server (%s down) first.\n' \
            "$NAME" "$secrets" "$NAME" >&2
        say_secrets_removed "$secrets" >&2
        exit 1 ;;
esac

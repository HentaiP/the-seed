#!/usr/bin/env sh
# Editable install of every package of The Seed SDK into the active Python interpreter, in dependency order.
#
#   sdk/python/dev-install.sh              # uses `python3`, or $PYTHON when it is set
#   PYTHON=.venv/bin/python sdk/python/dev-install.sh
#
# Extra arguments are passed to pip (for example `--no-index --find-links <wheel directory>` to install offline).
set -eu

# cd takes its path as given: a CDPATH from the environment could send a relative one elsewhere and print where it went.
unset CDPATH
HERE=$(cd "$(dirname "$0")" && pwd)
PYTHON=${PYTHON:-python3}

# Dependency order: every package comes after the ones it depends on.
PACKAGES="theseed-core theseed-fs theseed-pack theseed-world theseed-llm theseed-memory theseed-session theseed-probe
theseed-nexus theseed-mcp the-seed"

set --  "$@"
for package in $PACKAGES; do
    set -- "$@" -e "$HERE/$package"
done
"$PYTHON" -m pip install "$@"

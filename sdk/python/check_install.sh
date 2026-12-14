#!/usr/bin/env sh
# Install check for The Seed SDK, in two fresh virtual environments:
#   1. every package installed editable, one by one in dependency order, then the meta package `the-seed`;
#   2. the meta package installed normally (not editable) from wheels built from these local paths.
# In each: `seed --help`, `python -m theseed.cli --help`, `seed-mcp --help`, `seed audit kernel/runtime/examples/mistweir --strict` and
# `seed nexus --test`, and the packages must come from where that kind of install puts them. `seed-mcp` must start: from
# the checkout it runs from (editable), or, installed outside any checkout, only with `--checkout` (without it, it exits 2
# with one line naming the option).
#
#   sdk/python/check_install.sh [python] [work directory]
#   SEED_WHEELHOUSE=/path/to/wheels sdk/python/check_install.sh python3.11    # offline: setuptools and PyYAML from there
#
# The work directory (default: a new temporary one) holds the two environments and the wheels and is removed at the end,
# and so are the build/ and *.egg-info directories the builds leave next to the sources.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
PYTHON=${1:-python3}
WORK=${2:-}
OWN_WORK=0
if [ -z "$WORK" ]; then
    WORK=$(mktemp -d "${TMPDIR:-/tmp}/seed-install-check.XXXXXX")
    OWN_WORK=1
fi
mkdir -p "$WORK"
PACKAGES="theseed-core theseed-fs theseed-pack theseed-world theseed-llm theseed-memory theseed-session theseed-probe
theseed-nexus theseed-mcp"

cleanup() {
    for package in $PACKAGES the-seed; do
        rm -rf "$HERE/$package/build" "$HERE/$package/src/"*.egg-info
    done
    if [ "$OWN_WORK" = 1 ]; then
        rm -rf "$WORK"
    else
        rm -rf "$WORK/editable" "$WORK/regular" "$WORK/wheels" "$WORK/audit.out" "$WORK/mcp.err"
    fi
}
trap cleanup EXIT

INDEX=""
if [ -n "${SEED_WHEELHOUSE:-}" ]; then
    INDEX="--no-index --find-links $SEED_WHEELHOUSE"
fi

pip_in() {        # pip_in <venv> <arguments...>
    venv=$1
    shift
    # shellcheck disable=SC2086
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check $INDEX "$@"
}

commands_in() {   # commands_in <venv> <label>
    venv=$1
    label=$2
    cd "$REPO"
    "$venv/bin/seed" --help >/dev/null
    "$venv/bin/python" -m theseed.cli --help >/dev/null
    "$venv/bin/seed-mcp" --help >/dev/null
    "$venv/bin/seed" audit kernel/runtime/examples/mistweir --strict >"$WORK/audit.out"
    grep -q "## ✓ zones/zone-001" "$WORK/audit.out"
    "$venv/bin/seed" nexus --test >/dev/null
    where=$("$venv/bin/python" -c "import theseed.core, theseed.cli; print(theseed.core.__file__)")
    echo "$label: seed --help, python -m theseed.cli --help, seed-mcp --help, seed audit --strict, seed nexus --test passed (theseed.core from $where)"
    found=$("$venv/bin/python" -c "from theseed.mcp import tools; print(tools.REPO_DIR or '')")
    if [ -z "$found" ]; then
        if "$venv/bin/seed-mcp" --root kernel/runtime/examples/mistweir </dev/null 2>"$WORK/mcp.err"; then
            echo "$label: seed-mcp started outside a checkout without --checkout" >&2
            exit 1
        fi
        grep -q -- "--checkout" "$WORK/mcp.err"
        "$venv/bin/seed-mcp" --root kernel/runtime/examples/mistweir --checkout "$REPO" </dev/null
        echo "$label: seed-mcp lies in no checkout: refused without --checkout, started with it"
    else
        "$venv/bin/seed-mcp" --root kernel/runtime/examples/mistweir </dev/null
        echo "$label: seed-mcp started, serving the checkout it runs from ($found)"
    fi
}

echo "python: $("$PYTHON" -c 'import sys; print(sys.version.split()[0])') ($PYTHON)"

# 1. editable, one package at a time in dependency order, then the meta package
"$PYTHON" -m venv "$WORK/editable"
for package in $PACKAGES the-seed; do
    pip_in "$WORK/editable" -e "$HERE/$package"
done
commands_in "$WORK/editable" "editable"
"$WORK/editable/bin/python" - "$HERE" <<'EOF'
import sys
from pathlib import Path
import theseed.core, theseed.mcp
sdk = Path(sys.argv[1]).resolve()
for module in (theseed.core, theseed.mcp):
    assert sdk in Path(module.__file__).resolve().parents, (module.__name__, module.__file__)
EOF

# 2. not editable: wheels built from the local paths, then the meta package installed from them
"$PYTHON" -m venv "$WORK/regular"
mkdir -p "$WORK/wheels"
for package in $PACKAGES the-seed; do
    # shellcheck disable=SC2086
    "$WORK/regular/bin/python" -m pip wheel --quiet --disable-pip-version-check --no-deps $INDEX -w "$WORK/wheels" \
        "$HERE/$package"
done
pip_in "$WORK/regular" --find-links "$WORK/wheels" the-seed
commands_in "$WORK/regular" "regular"
"$WORK/regular/bin/python" - "$HERE" <<'EOF'
import sys
from pathlib import Path
import theseed.core, theseed.mcp
sdk = Path(sys.argv[1]).resolve()
for module in (theseed.core, theseed.mcp):
    where = Path(module.__file__).resolve()
    assert sdk not in where.parents and "site-packages" in where.parts, (module.__name__, where)
EOF
"$WORK/regular/bin/python" -m pip list --disable-pip-version-check 2>/dev/null | grep -i -E "^(the-seed|theseed-|pyyaml)" | tr -s ' ' | sort
echo "install check passed"

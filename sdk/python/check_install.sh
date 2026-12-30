#!/usr/bin/env sh
# Install check for The Seed SDK, in two fresh virtual environments:
#   1. every package installed editable, one by one in dependency order, then the meta package `the-seed`;
#   2. every package installed normally (not editable) from the wheels built from these local paths, each wheel given to
#      pip as a file: pip is never given an SDK name it could resolve from a package index, only the third-party
#      dependencies (PyYAML, markdown-it-py) are left to it.
# In each: `seed --help`, `python -m theseed.cli --help`, `seed-mcp --help`, `seed audit kernel/runtime/examples/mistweir --strict` and
# `seed nexus --test`, and the packages must come from where that kind of install puts them: pip's record of where each
# SDK distribution came from must name the package directory or the wheel the check made (tests/installed_from.py).
# theseed-nexus is installed with its `sign` extra (`-e <dir>[sign]`, `<wheel>[sign]`), so pip takes cryptography from
# what the extra declares, and in each environment the installed `seed` makes a key, signs an export, verifies it and
# imports it home (tests/nexus_signed_roundtrip.py): a wrong extra fails the check. Offline, the wheelhouse must then hold
# cryptography and its dependencies too.
# `seed-mcp` must start: from the checkout it runs from (editable), or, installed outside any checkout, only with
# `--checkout` (without it, it exits 2 with one line naming the option).
#
#   sdk/python/check_install.sh [python] [work directory]
#   SEED_WHEELHOUSE=/path/to/wheels sdk/python/check_install.sh python3.11    # offline: setuptools, PyYAML,
#                                                                             markdown-it-py and mdurl from there
#
# The check writes and removes nothing but a directory of its own: a new one (mktemp -d) inside the work directory, which
# must exist (default: the temporary directory). The sources are copied there first (the packages, and templates/ with
# the kernel spec, which is what makes the copy a checkout to seed-mcp), the build/, dist/ and *.egg-info directories a
# build may have left next to them are pruned from the copy, and every install and build is made from that copy, so
# whatever they leave is the copy's. On every exit (success, failure, or SIGHUP, SIGINT, SIGTERM) that one directory
# is removed, and nothing else is: not the checkout's files, not what the work directory held already.
#
# It follows no symbolic link out of that directory. Copied as it is, a link among the sources would be a link in the
# copy, and what the check prunes or a build writes below it would lie outside its own directory: a link anywhere in
# what it copies is refused (exit 2) before anything is run or made, the prune walks the copy without following a link,
# and the copy is looked at again, for a link, before anything is built from it.
set -eu
# cd takes every path as given: with a CDPATH from the environment, a relative one could name another directory (and cd
# would print it, into the path the check keeps).
unset CDPATH

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
PYTHON=${1:-python3}
PARENT=${2:-${TMPDIR:-/tmp}}
PACKAGES="theseed-core theseed-fs theseed-pack theseed-world theseed-llm theseed-memory theseed-session theseed-probe
theseed-nexus theseed-mcp"

WORK=""
cleanup() {
    if [ -n "$WORK" ]; then
        rm -rf "$WORK"
    fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# refuse_links PATH: exit 2, naming every one, when PATH is or holds a symbolic link (find without -H or -L follows
# none, PATH itself included).
refuse_links() {
    links=$(find "$1" -type l -print)
    if [ -n "$links" ]; then
        echo "check_install.sh: a symbolic link, which the check does not copy (what it prunes or builds below one would" \
            "lie outside its own directory):" >&2
        printf '%s\n' "$links" >&2
        exit 2
    fi
}

# prune_artifacts: what a build may have left next to the sources, removed from the copy only, by a walk below it that
# follows no link (find without -H or -L): each package's build/, dist/ and *.egg-info, the *.egg-info of its src/, and
# every __pycache__. A link with one of those names is removed as itself.
prune_artifacts() {
    (
        cd "$SOURCES"
        find . -mindepth 2 -maxdepth 2 \( -name build -o -name dist -o -name '*.egg-info' \) -prune -exec rm -rf {} +
        find . -mindepth 3 -maxdepth 3 -path './*/src/*.egg-info' -prune -exec rm -rf {} +
    )
    find "$COPY" -name __pycache__ -type d -prune -exec rm -rf {} +
}

if [ ! -d "$PARENT" ]; then
    echo "check_install.sh: the work directory $PARENT is not a directory" >&2
    exit 2
fi
# Every path the check keeps is absolute: it changes to the checkout to run the commands, and a relative one would then
# name another place (for the cleanup too).
PARENT=$(cd "$PARENT" && pwd)
case $PYTHON in
    */*) PYTHON=$(cd "$(dirname "$PYTHON")" && pwd)/$(basename "$PYTHON") ;;
esac
if [ -n "${SEED_WHEELHOUSE:-}" ]; then
    SEED_WHEELHOUSE=$(cd "$SEED_WHEELHOUSE" && pwd)
fi
for source in "$REPO/templates" "$REPO/kernel/KERNEL_SPEC.md"; do     # before anything is run or made
    refuse_links "$source"
done
for package in $PACKAGES the-seed; do
    refuse_links "$HERE/$package"
done
VERSION=$("$PYTHON" -c 'import sys; print(sys.version.split()[0])')
WORK=$(mktemp -d "$PARENT/seed-install-check.XXXXXX")

# The copy: sdk/python's packages, templates/ and kernel/KERNEL_SPEC.md, laid out as in the checkout, without the
# artifacts of an earlier build, and with no link in it before anything is built from it.
COPY="$WORK/checkout"
SOURCES="$COPY/sdk/python"
mkdir -p "$SOURCES" "$COPY/kernel"
cp -R "$REPO/templates" "$COPY/templates"
cp "$REPO/kernel/KERNEL_SPEC.md" "$COPY/kernel/KERNEL_SPEC.md"
for package in $PACKAGES the-seed; do
    cp -R "$HERE/$package" "$SOURCES/$package"
done
prune_artifacts
refuse_links "$COPY"

INDEX=""          # --no-index --find-links; the wheelhouse path follows as one argument, quoted at each call
if [ -n "${SEED_WHEELHOUSE:-}" ]; then
    INDEX="--no-index --find-links"
fi

pip_in() {        # pip_in <venv> <arguments...>
    venv=$1
    shift
    # shellcheck disable=SC2086
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check $INDEX \
        ${SEED_WHEELHOUSE:+"$SEED_WHEELHOUSE"} "$@"
}

installed_from() {   # installed_from <venv> <wheel or package directory...>: pip's record of each SDK distribution
    venv=$1
    shift
    "$venv/bin/python" "$HERE/tests/installed_from.py" "$@"
}

# with_extra <package> <path>: the path as pip is given it: theseed-nexus with its `sign` extra, every other as it is.
with_extra() {
    if [ "$1" = theseed-nexus ]; then
        printf '%s[sign]' "$2"
    else
        printf '%s' "$2"
    fi
}

# install_built_wheels <venv>: the one wheel built for each package, every one given to pip as a file (an SDK name is
# never given: pip could resolve it from a package index; theseed-nexus's with its `sign` extra), then shown to be what
# the environment holds.
install_built_wheels() {
    venv=$1
    set --
    for package in $PACKAGES the-seed; do
        count=0
        for wheel in "$WORK/wheels/$package"/*.whl; do
            if [ -f "$wheel" ]; then
                count=$((count + 1))
                set -- "$@" "$(with_extra "$package" "$wheel")"
            fi
        done
        if [ "$count" -ne 1 ]; then
            echo "check_install.sh: pip built $count wheels for $package, not one" >&2
            exit 1
        fi
    done
    pip_in "$venv" "$@"
    for given in "$@"; do          # the wheels themselves, without the extra
        shift
        set -- "$@" "${given%\[sign\]}"
    done
    installed_from "$venv" "$@"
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
    "$venv/bin/python" -I "$HERE/tests/nexus_signed_roundtrip.py" "$venv/bin/seed" \
        "$REPO/kernel/runtime/examples/mistweir" "$WORK"
    where=$("$venv/bin/python" -c "import theseed.core, theseed.cli; print(theseed.core.__file__)")
    echo "$label: seed --help, python -m theseed.cli --help, seed-mcp --help, seed audit --strict, seed nexus --test, the signed round trip passed (theseed.core from $where)"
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

echo "python: $VERSION ($PYTHON)"

# 1. editable, one package at a time in dependency order, then the meta package (all of them the copy's)
"$PYTHON" -m venv "$WORK/editable"
for package in $PACKAGES the-seed; do
    pip_in "$WORK/editable" -e "$(with_extra "$package" "$SOURCES/$package")"
done
commands_in "$WORK/editable" "editable"
"$WORK/editable/bin/python" - "$COPY" <<'EOF'
import sys
from pathlib import Path
import theseed.core, theseed.mcp
from theseed.mcp import tools
copy = Path(sys.argv[1]).resolve()
for module in (theseed.core, theseed.mcp):
    assert copy / "sdk" / "python" in Path(module.__file__).resolve().parents, (module.__name__, module.__file__)
assert tools.REPO_DIR == copy, ("the checkout an editable install serves", tools.REPO_DIR, copy)
EOF
set --
for package in $PACKAGES the-seed; do
    set -- "$@" "$SOURCES/$package"
done
installed_from "$WORK/editable" "$@"

# 2. not editable: a wheel built from the copy for each package, in a directory of its own, then all of them installed
"$PYTHON" -m venv "$WORK/regular"
mkdir "$WORK/wheels"
for package in $PACKAGES the-seed; do
    mkdir "$WORK/wheels/$package"
    # shellcheck disable=SC2086
    "$WORK/regular/bin/python" -m pip wheel --quiet --disable-pip-version-check --no-deps $INDEX \
        ${SEED_WHEELHOUSE:+"$SEED_WHEELHOUSE"} -w "$WORK/wheels/$package" "$SOURCES/$package"
done
install_built_wheels "$WORK/regular"
commands_in "$WORK/regular" "regular"
"$WORK/regular/bin/python" - "$COPY" "$HERE" <<'EOF'
import sys
from pathlib import Path
import theseed.core, theseed.mcp
copy, sources = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
for module in (theseed.core, theseed.mcp):
    where = Path(module.__file__).resolve()
    assert copy not in where.parents and sources not in where.parents and "site-packages" in where.parts, (module.__name__, where)
EOF
"$WORK/regular/bin/python" -m pip list --disable-pip-version-check 2>/dev/null | grep -i -E "^(the-seed|theseed-|pyyaml|markdown-it-py|mdurl|cryptography)" | tr -s ' ' | sort
echo "install check passed"

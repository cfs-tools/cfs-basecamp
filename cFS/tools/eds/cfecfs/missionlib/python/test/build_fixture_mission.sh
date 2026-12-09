#!/bin/sh
#
# Build a separate "tblqtest" mission that adds the EDS-only table fixtures in
# fixtures/tblq_fixture to a copy of the Basecamp tree.  The fixture mission is
# used by test_table_query.py to cover cases the stock Basecamp database does
# not contain (duplicate table names across apps, several components, packages
# with no tables, unmapped table interfaces).
#
# The source tree is copied, never modified.
#
# Usage: build_fixture_mission.sh <basecamp-repo-root> <output-dir>
#
# On success the fixture libraries are in <output-dir>/src/cFS/build-native_eds/exe/lib
#
set -eu

if [ $# -ne 2 ]; then
    echo "Usage: $0 <basecamp-repo-root> <output-dir>" >&2
    exit 1
fi

REPO=$(cd "$1" && pwd)
OUT=$(mkdir -p "$2" && cd "$2" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
SRC="$OUT/src"

if [ ! -f "$REPO/cFS/basecamp_defs/targets.cmake" ]; then
    echo "$REPO does not look like a Basecamp repository" >&2
    exit 1
fi

rm -rf "$SRC"
mkdir -p "$SRC"

# Copy the tree without build outputs or VCS metadata
(cd "$REPO" && tar --exclude='./.git' --exclude='./cFS/build-*' -cf - .) | (cd "$SRC" && tar -xf -)

mkdir -p "$SRC/usr/apps"
cp -R "$HERE/fixtures/tblq_fixture" "$SRC/usr/apps/tblq_fixture"

TARGETS="$SRC/cFS/basecamp_defs/targets.cmake"
sed -i 's/^SET(MISSION_NAME "basecamp")/SET(MISSION_NAME "tblqtest")/' "$TARGETS"
grep -q '^SET(MISSION_NAME "tblqtest")' "$TARGETS" || {
    echo "Unable to set the fixture mission name in $TARGETS" >&2
    exit 1
}
printf '\nlist(APPEND MISSION_GLOBAL_APPLIST tblq_fixture)\n' >> "$TARGETS"

cd "$SRC/cFS"
make native_eds.prep
make native_eds.install

echo "Fixture mission libraries: $SRC/cFS/build-native_eds/exe/lib"

#!/bin/sh
# Build the Windows zip. Usage: tools/build_package.sh <folder holding bleak and winrt> <output.zip>
# vendor/ and baseline/ are not in Git: the first is third-party, the second is private.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd); work=$(mktemp -d); app="$work/Tiguan-Survey"
mkdir "$app"
cd "$here"
cp -r tiguan_survey tests ./*.cmd README.md PASSIVE-CAN.md "$app"
[ -d baseline ] && cp -r baseline "$app"
cp -r "$1" "$app/vendor"
find "$app" -name __pycache__ -type d -prune -exec rm -r {} +
out=$(realpath -m "$2"); [ ! -e "$out" ] || { echo "$out already exists" >&2; exit 1; }
mkdir -p "$(dirname "$out")"
cd "$work" && python3 -m zipfile -c "$out" Tiguan-Survey
rm -r "$work"

#!/usr/bin/env bash
# Clone the 6 SWE-bench Lite dev-split projects (used only to choose settings).
cd "$(dirname "$0")/repos"
for r in sqlfluff/sqlfluff marshmallow-code/marshmallow pvlib/pvlib-python pylint-dev/astroid pyvista/pyvista pydicom/pydicom; do
  d="${r/\//__}"
  [ -d "$d/.git" ] || git clone --quiet --no-checkout "https://github.com/$r.git" "$d" && echo "ok $d"
done
echo ALLDONE

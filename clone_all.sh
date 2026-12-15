#!/usr/bin/env bash
# Clone the 12 SWE-bench Lite projects (full history: each issue needs its own base commit).
cd "$(dirname "$0")/repos"
for r in psf/requests pallets/flask mwaskom/seaborn pylint-dev/pylint pydata/xarray pytest-dev/pytest sphinx-doc/sphinx astropy/astropy scikit-learn/scikit-learn matplotlib/matplotlib sympy/sympy django/django; do
  d="${r/\//__}"
  [ -d "$d/.git" ] || git clone --quiet --no-checkout "https://github.com/$r.git" "$d" && echo "ok $d $(date +%H:%M:%S)"
done
echo ALLDONE

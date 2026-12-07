#!/bin/sh
# Inside the R engine's test image (run-tests.sh): copy the checkout from /src, install
# pytacheck with its API extra and its test tools (pure Python: the image has no compiler),
# then run the real-R tests twice with no skip allowed. Extra arguments go to both pytest runs.
set -eu
selection="tests/rengine tests/statout_core/test_r_capture.py"
mkdir /work
tar -C /src --exclude=./.venv --exclude=./.git -cf - . | tar -C /work -xf -
chown -R tester:tester /work
cd /work
export UV_PYTHON_PREFERENCE=only-system UV_PYTHON=/usr/bin/python3 UV_LINK_MODE=copy \
  UV_CACHE_DIR=/tmp/uv-cache METACHECK_PURE_PYTHON=1 PYTHONDONTWRITEBYTECODE=1
as_tester() {
  setpriv --reuid=tester --regid=tester --init-groups env HOME=/home/tester "$@"
}
as_tester uv sync --locked --extra api --quiet
pytest="/work/.venv/bin/python -m pytest -p no:cacheprovider -rs"

# Runs a pytest command, shows its output, and fails on a failure or on any skip: also a
# skip that METACHECK_REQUIRE_R cannot see (a whole file skipped while it is collected).
checked() {
  log=$(mktemp)
  rc=$(mktemp)
  { "$@"; echo $? >"$rc"; } 2>&1 | tee "$log"
  [ "$(cat "$rc")" = 0 ] || exit 1
  if grep -Eq '^=+ .*[0-9]+ skipped' "$log"; then
    echo "in-container.sh: a real-R test was skipped" >&2
    exit 1
  fi
}

if [ -n "${METACHECK_R_RECORD:-}" ]; then  # record-answer.sh: R's answer for the six modules
  as_tester env METACHECK_R_RECORD="$METACHECK_R_RECORD" $pytest -m r \
    tests/rengine/test_r_engine_real.py::test_paper_check_runs_the_six_modules_in_r
  exit 0
fi

echo "== 1. as an unprivileged user: -m r"
# shellcheck disable=SC2086
checked as_tester env METACHECK_REQUIRE_R=1 $pytest -m r $selection "$@"

echo "== 2. as root, each run as the run user svr through Rscript-isolated: -m 'r or r_root'"
# shellcheck disable=SC2086
checked env METACHECK_REQUIRE_R=1 METACHECK_R_RUN_USER=svr \
  METACHECK_R_RUN_DIR=/var/lib/metacheck-r-run \
  METACHECK_R_ENGINE_RSCRIPT=/usr/local/bin/Rscript-isolated \
  $pytest -m "r or r_root" $selection "$@"

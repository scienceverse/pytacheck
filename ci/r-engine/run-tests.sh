#!/usr/bin/env bash
# Runs the R engine's real-R tests against R metacheck itself, in the test image (build.sh),
# with no test allowed to skip (METACHECK_REQUIRE_R=1):
#   1. as an unprivileged user: pytest -m r over the R engine's selection;
#   2. as root, with a run user and the isolating wrapper (Rscript-isolated):
#      pytest -m "r or r_root" over the same selection.
# The checkout is copied into the container, which changes nothing in it. Needs Docker that
# allows --cap-add SYS_ADMIN (the wrapper's network namespace). METACHECK_R_IMAGE names an
# image built already; otherwise build.sh builds it.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/../.." && pwd)
image=${METACHECK_R_IMAGE:-}
if [[ -z $image ]] || ! docker image inspect "$image" >/dev/null 2>&1; then
  image=$("$here/build.sh")
fi
exec docker run --rm --init --cap-add SYS_ADMIN -v "$root:/src:ro" "$image" \
  sh /src/ci/r-engine/in-container.sh "$@"

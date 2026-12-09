#!/usr/bin/env bash
# Records R's answer for the six modules on the demo paper (tests/rengine/data/r_six_modules.json)
# with the test image's R metacheck. Run it when ci/r-engine/pins.env moves to another commit,
# and review the difference: the real-R test compares with this file.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=$(cd "$here/../.." && pwd)
image=${METACHECK_R_IMAGE:-}
if [[ -z $image ]] || ! docker image inspect "$image" >/dev/null 2>&1; then
  image=$("$here/build.sh")
fi
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
chmod 0777 "$out"
docker run --rm --init -v "$root:/src:ro" -v "$out:/out" -e METACHECK_R_RECORD=/out/answer.json \
  "$image" sh /src/ci/r-engine/in-container.sh
cp "$out/answer.json" "$root/tests/rengine/data/r_six_modules.json"
echo "recorded tests/rengine/data/r_six_modules.json"

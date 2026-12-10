#!/usr/bin/env bash
# Builds the R engine's test image (the Dockerfile beside this file) for the R metacheck
# commit of pins.env, or of METACHECK_R_COMMIT when it is set, and prints the image's name
# (pytacheck-r-engine:<first 12 hex digits of the commit>, or METACHECK_R_IMAGE).
#
# METACHECK_SRC names a local metacheck checkout to take the commit from (git archive);
# without it the commit is fetched from GitHub. Needs Docker and the network (Debian,
# Posit Package Manager, GitHub).
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=pins.env
. "$here/pins.env"
commit=${METACHECK_R_COMMIT:-$METACHECK_COMMIT}
if [[ ! $commit =~ ^[0-9a-f]{40}$ ]]; then
  echo "build.sh: the metacheck commit must be a full commit hash: $commit" >&2
  exit 2
fi
image=${METACHECK_R_IMAGE:-pytacheck-r-engine:${commit:0:12}}
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
cp "$here/Dockerfile" "$here/install-packages.R" "$here/Rscript-isolated" "$ctx/"
mkdir "$ctx/metacheck"
if [[ -n ${METACHECK_SRC:-} ]]; then
  git -C "$METACHECK_SRC" archive --format=tar "$commit" | tar -x -C "$ctx/metacheck"
else
  git init -q "$ctx/fetch"
  git -C "$ctx/fetch" fetch -q --depth 1 https://github.com/scienceverse/metacheck.git "$commit"
  git -C "$ctx/fetch" archive --format=tar "$commit" | tar -x -C "$ctx/metacheck"
  rm -rf "$ctx/fetch"
fi
docker build --tag "$image" \
  --build-arg R_DEBIAN_VERSION="$R_DEBIAN_VERSION" \
  --build-arg PANDOC_DEBIAN_VERSION="$PANDOC_DEBIAN_VERSION" \
  --build-arg CRAN_SNAPSHOT="$CRAN_SNAPSHOT" \
  --build-arg METACHECK_COMMIT="$commit" \
  "$ctx" >&2
echo "$image"

# The R engine's test image (docs/R_ENGINE.md, "Testing against real R"): Debian 13 with
# Debian's own R and no compiler, R metacheck's Imports as Debian 13 binaries from a dated
# Posit Package Manager snapshot, R metacheck at a pinned commit (its DESCRIPTION names the
# commit, as an installation from GitHub does), Python for pytacheck, and the run user and
# wrapper of the isolation tests. build.sh beside this file prepares the context and builds it.
FROM debian:13@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2
ARG R_DEBIAN_VERSION
ARG PANDOC_DEBIAN_VERSION
ARG CRAN_SNAPSHOT
ARG METACHECK_COMMIT
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=UTC

# R and Pandoc without Recommends (r-base-dev would bring the compiler), the system libraries the
# package binaries link to (found with ldd below), and Python for pytacheck
RUN apt-get update -q \
 && apt-get install -q -y --no-install-recommends \
      "r-base-core=${R_DEBIAN_VERSION}" "pandoc=${PANDOC_DEBIAN_VERSION}" ca-certificates \
      libarchive13t64 libwebpmux3 libxml2 libuv1t64 libpoppler-cpp2 python3 \
 && rm -rf /var/lib/apt/lists/* \
 && pandoc --version >/dev/null \
 && for tool in cc gcc g++ gfortran make; do \
      if command -v "$tool" >/dev/null; then echo "$tool came with R" >&2; exit 1; fi; \
    done

ENV R_LIBS=/opt/metacheck-r/lib
COPY install-packages.R /tmp/install-packages.R
COPY metacheck /tmp/metacheck
RUN mkdir -p "$R_LIBS" \
 && Rscript /tmp/install-packages.R /tmp/metacheck "$CRAN_SNAPSHOT" \
 && if find "$R_LIBS" -name '*.so' -exec ldd {} + 2>/dev/null | grep 'not found'; then exit 1; fi

# R metacheck from the commit's tree, named in its DESCRIPTION as pak names a GitHub install
RUN sed -i -e '$a\' /tmp/metacheck/DESCRIPTION \
 && printf 'RemoteType: github\nRemoteHost: api.github.com\nRemoteUsername: scienceverse\nRemoteRepo: metacheck\nRemoteSha: %s\n' \
      "$METACHECK_COMMIT" >> /tmp/metacheck/DESCRIPTION \
 && R CMD INSTALL --no-test-load --no-docs --no-html --library="$R_LIBS" /tmp/metacheck \
 && rm -rf /tmp/metacheck /tmp/install-packages.R \
 && Rscript -e 'suppressPackageStartupMessages(library(metacheck))' \
      -e 'stopifnot(identical(packageDescription("metacheck")$RemoteSha, Sys.getenv("METACHECK_COMMIT")))'

COPY --from=ghcr.io/astral-sh/uv:0.9.8@sha256:08f409e1d53e77dfb5b65c788491f8ca70fe1d2d459f41c89afa2fcbef998abe /uv /usr/local/bin/uv
COPY Rscript-isolated /usr/local/bin/Rscript-isolated
# svr: the run user of the isolation tests; tester: who runs the other tests; the run folder
# of the isolated runs belongs to root and is open to others (0711)
RUN chmod 0755 /usr/local/bin/Rscript-isolated \
 && useradd --system --user-group --home-dir /var/lib/svr-r --shell /usr/sbin/nologin svr \
 && install -d -o svr -g svr -m 0700 /var/lib/svr-r \
 && useradd --create-home --shell /bin/sh tester \
 && install -d -o root -g root -m 0711 /var/lib/metacheck-r-run
LABEL pytacheck.metacheck-commit=$METACHECK_COMMIT pytacheck.cran-snapshot=$CRAN_SNAPSHOT

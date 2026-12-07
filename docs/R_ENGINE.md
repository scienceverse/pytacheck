# The R engine

pytacheck can run the checks of R metacheck itself, the package it ports, and show
their results with its own report. Where R can run metacheck, R is the default engine
of the app (the REST API stays on Python unless started with `--engine r`): R metacheck is the reference, and pytacheck's Python
modules are an experimental, faster port with best-effort parity to R. Reading the paper stays the same: R reads the same
bibr JSON or GROBID XML file that pytacheck read. Only the checks differ.

```sh
pip install "metacheck[r]"     # names the choice; it adds no Python package
pytacheck r-engine             # can R metacheck run here, and which versions?
```

Each run starts `Rscript` once (`src/metacheck/rengine/run.R`), which loads metacheck,
runs the modules and writes their outputs as canonical JSON (`canonical.R`, the encoder
of the parity tooling). pytacheck turns them into `ModuleOutput` objects and renders
them as it renders its own. Starting R and loading metacheck take a few seconds per run.
A run that reaches its time limit, is stopped, or whose process is ended (a hosted run
at its limit) ends R and everything R started, also what left R's session (processx, which
some modules use, starts its children with `setsid()`). Only then is R's result read.

## Installing R and metacheck

The R engine needs R 4.5 or later (metacheck needs it, U1) with the metacheck R package
and its imports.
pytacheck uses `METACHECK_R_ENGINE_RSCRIPT`, else `METACHECK_RSCRIPT`, else the first
`Rscript` on the `PATH`.

From R:

```r
install.packages("pak")
pak::pak("scienceverse/metacheck@dev")
```

Without root, on Linux, the pinned environment of the parity tooling works too
(R 4.5.3 and conda-forge builds of metacheck's imports; about 2 GB):

```sh
micromamba create -y -p /opt/metacheck-r --file parity/r/conda-linux-64.lock
git clone --branch dev https://github.com/scienceverse/metacheck /tmp/metacheck
LANG=C.UTF-8 /opt/metacheck-r/bin/R CMD INSTALL --no-test-load /tmp/metacheck
export METACHECK_R_ENGINE_RSCRIPT=/opt/metacheck-r/bin/Rscript
pytacheck r-engine
```

Online and LLM modules need the same network access and keys in R as in Python (R reads
the same environment).

## Where it is used

* **In Python:** `metacheck.rengine.run("paper.json", ["stat_check", "marginal"])` gives
  the module outputs by name; `render_module_outputs(outputs, paper,
  version=rengine.report_version(...))` makes the report.
* **The REST API:** `engine=r` or `engine=python` on `POST /paper/check`; a request that
  names neither uses Python, so clients such as the Platform keep Python's results when
  R is installed. `pytacheck serve --engine r` makes R the server's default. See
  [API.md](API.md#the-r-engine).
* **The app:** "Run checks with: R metacheck 0.3.3.2 / Python 0.4.0a2 (experimental)"
  under "Read PDFs with", with R chosen; each choice names the version it runs, and so
  does the page's title ("R metacheck 0.3.3.2 · Python 0.4.0a2 (experimental)"). It is
  shown where R runs metacheck; on a shared server
  (`--hosted`) only with `METACHECK_APP_R_ENGINE=on`, and `METACHECK_APP_R_ENGINE=off`
  hides it (and runs Python) anywhere. With R the page offers only R
  metacheck's checks (not `author_check`, `figure_table_refs`, `license_check` or packs)
  and checks papers only, not data packages. R runs the shared data check too, without
  the local concept classifier (D33), and does not report its progress. The report header
  names R metacheck's version and the results line says "with R metacheck 0.3.3.2" (or
  "with Python 0.4.0a2 (experimental)" after a Python run).

## Limits

Behind the REST API an R run has a time limit (`METACHECK_R_TIMEOUT`, 240 seconds; a 504
`engine_timeout`) and a slot of its own: `METACHECK_API_MAX_R_RUNS` R runs at a time
(default 1), for which a request waits at most `METACHECK_R_SLOT_WAIT` seconds (300; then a
503 `engine_busy`). A client that goes away stops its run. `GET /engines` reports the limits;
the error codes are in [API.md](API.md#the-r-engine).

A server that is stopped (SIGTERM) answers the requests in flight, each R run within its time
limit, and then ends every R process that is left. A process manager must give it longer
than `METACHECK_R_TIMEOUT` (supervisord's `stopwaitsecs`, systemd's `TimeoutStopSec`):
otherwise it is killed first, and the R runs it started are ended only when the next server
starts (it ends every process of its run users).

## Isolation

R metacheck runs the code of a paper's modules on a stranger's upload. pytacheck running as
root therefore never runs R as root: without a run user every caller (the REST API, the app,
`pytacheck r-engine`, `metacheck.rengine.run()`) refuses the R engine (the API answers 503
`engine_unavailable`, and `pytacheck serve --engine r` does not start; the app offers only
Python). With one:

* `METACHECK_R_RUN_USER`: the unprivileged users R runs as, separated by commas, one for
  each R run at a time (so at least `METACHECK_API_MAX_R_RUNS` of them). Each must be a user
  of its own: after every run, and when the server starts and stops, **every** process of the
  run user is ended.
* `METACHECK_R_RUN_DIR`: a folder of root's that only root may write to and others may pass
  (mode 0711). Each run gets a folder in it (the request, a copy of the paper, the runner and
  R's `TMPDIR`) that is handed to the run user without following links, and removed after the
  run.
* `METACHECK_R_ENGINE_RSCRIPT`: a wrapper that drops to the run user and starts `Rscript`.
  pytacheck does not change its own user: it starts the wrapper with only `PATH`, the locale
  variables, `R_*` variables, `TMPDIR`, `METACHECK_R_RUN_USER` (the user of this run) and
  `METACHECK_R_RUN_ID` (the mark of this run's processes). The server's keys stay with the
  server.

The run user is enforced as well as asked for: R's result must be a plain file of the run
user's (one link, not a symbolic link, not a pipe) under 128 MiB, so a wrapper that did not drop
to the run user fails every run. R's error output is never read from the run's folder.
`engine_build.isolated` is `true` for a server with run users.

`ci/r-engine/Rscript-isolated` is such a wrapper, the one the tests use (abridged):

```sh
exec env -i PATH=/usr/bin:/bin HOME=/var/lib/svr-r TMPDIR="$tmp" LANG=C.UTF-8 LC_ALL=C.UTF-8 \
  R_LIBS="$R_LIBS" R_LIBS_USER=/nonexistent R_LIBS_SITE=/nonexistent \
  R_ENVIRON_USER=/dev/null R_PROFILE_USER=/dev/null R_MAX_VSIZE=1536M \
  unshare --net -- setpriv --reuid="$user" --regid="$user" --clear-groups --no-new-privs \
    --inh-caps=-all --bounding-set=-all -- choom -n 1000 -- prlimit --as=4294967296 -- \
    /usr/bin/Rscript "$@"
```

It gives R no network (`unshare --net`: online modules need a wrapper that allows what they
reach), no groups or capabilities, a memory limit, and makes R the first process the kernel
ends when memory runs out. A deployment that needs online modules or other limits writes its
own; the contract is: run `Rscript` with the arguments given, as `METACHECK_R_RUN_USER`.

## Provenance

`engine_build` on each `/paper/check` answer and `GET /engines` name the bridge
(pytacheck's version and `METACHECK_BUILD_COMMIT`), R's version, R metacheck's version and
commit, and whether R runs isolated. The commit is the `RemoteSha` of R metacheck's
DESCRIPTION, which `pak` and `remotes` write when they install from GitHub; a package
installed from a folder has none unless it is added (as `ci/r-engine/Dockerfile` does).
`pytacheck r-engine` and `metacheck.rengine.info()` give the same.

## Testing against real R

The tests marked `r` run R metacheck itself: `/paper/check` with `engine=r` for the six
modules the Platform runs (`power`, `marginal`, `stat_check`, `stat_effect_size`,
`stat_p_exact`, `stat_p_nonsig`) compared with the answer recorded in
`tests/rengine/data/r_six_modules.json`, a 504 at a 2-second limit, no process left behind
(also a processx child in a session of its own), and the `engine_build` fields. The tests
marked `r_root` check the isolation as root, with a run user and a wrapper: R cannot read
root's files, has no network and no server key, and a link left in place of the result is
refused. Both skip where they cannot run; with `METACHECK_REQUIRE_R=1` a skip fails (and
`ci/r-engine/in-container.sh` fails on any skip pytest reports, also a whole file's).

`ci/r-engine/` runs them in Docker, as the r-engine CI job does:

```sh
ci/r-engine/run-tests.sh          # builds the image if needed, then both runs below
```

The image (`ci/r-engine/Dockerfile`) is Debian 13 with Debian's own R (`r-base-core`,
4.5.0), metacheck's imports as binaries from Posit's dated snapshot of CRAN, and R metacheck
at the commit in `ci/r-engine/pins.env` (`METACHECK_R_COMMIT` overrides it;
`METACHECK_SRC` builds from a local clone instead of GitHub). Inside it the tests run twice
with no skip allowed: as an unprivileged user (`-m r`), then as root with the run user
`svr` and `Rscript-isolated` (`-m "r or r_root"`). Moving the pin to another R metacheck
needs the answer recorded again: `ci/r-engine/record-answer.sh` writes it, and the
difference is reviewed with the change.

## What differs from Python

The two engines give different results on the same paper on purpose:
[UPSTREAM_ISSUES.md](UPSTREAM_ISSUES.md) lists pytacheck's deliberate differences
(D-entries) and the metacheck issues it fixes (U-entries). pytacheck is compared against
the R commit in `parity/UPSTREAM.toml`; a newer R metacheck differs beyond that list
until the next upstream sync. How the R engine shows R's results is D129. R is slower:
about 2.5 to 3 times on the benchmark corpus (`docs/design/PERF_REPORT.md`).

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
the same environment), except the server's own keys: R never gets the API's bearer key
(`METACHECK_API_KEY`, `PYTACHECK_API_KEY`) or the hosted app's tokens (`METACHECK_APP_TOKENS`).

## Where it is used

* **In Python:** `metacheck.rengine.run("paper.json", ["stat_check", "marginal"])` gives
  the module outputs by name; `metacheck.rengine.run_repository("repo.zip")` runs R's
  repository chain (`repo_check`, `code_check`, `data_check`, `codebook_check`) on a folder
  or archive; `render_module_outputs(outputs, paper, version=rengine.report_version(...))`
  makes the report.
* **The REST API:** `engine=r` or `engine=python` on `POST /paper/check` and
  `POST /package/check`; a request that names neither uses Python, so clients such as the
  Platform keep Python's results when R is installed. `pytacheck serve --engine r` makes R
  the server's default for `/paper/check` (`/package/check` always defaults to `python`).
  On `/paper/check`, `report_style=checklist` (valid with `engine=r` and `report=true`)
  builds R metacheck's own static checklist page from the same single module run, without
  rendering the paper's text as R Markdown: Pandoc on `PATH` (2.15 or later, run with
  `--sandbox`, for at most 30 seconds and with a 512 MiB heap) converts the page's Markdown,
  and pytacheck sanitizes the result with an allowlist (nh3) before it reports it, the
  modules' text on its own, without the template's class names and ids. The page is capped
  at `METACHECK_R_CHECKLIST_MAX_BYTES` (8 MiB) and falls back to pytacheck's layout
  (`report_style_used: "pytacheck"`) if it cannot be built; a client chooses how to show
  `report_html` from `report_style_used`. `results[*].report` then holds
  the modules' reports as written for the checklist. See [API.md](API.md#the-r-engine).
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

Behind the REST API an R run has a time limit (`METACHECK_R_TIMEOUT`, 240 seconds for
`/paper/check`; `METACHECK_PACKAGE_R_TIMEOUT`, 300 seconds for `/package/check`, further
bounded by `deadline_seconds - 15` when a deadline is sent; a 504 `engine_timeout`) and a
slot of its own: `METACHECK_API_MAX_R_RUNS` R runs at a time (default 1), shared between
paper and package R runs. A paper request waits for an R slot at most `METACHECK_R_SLOT_WAIT`
seconds (300; then a 503 `engine_busy`), as it does for a free run user (Isolation); a
package request waits at most 60 seconds for each (and refuses with 503 `engine_busy` before
starting R if fewer than 60 seconds of `deadline_seconds` remain). A package link's download
keeps those 60 seconds for R: it may take what the deadline leaves less 60 seconds (at least 10,
at most the hosted download limit). That limit is looked at only once each MiB of the download
has arrived: the waits for the host (up to 20 seconds to connect and 60 seconds for each answer
or piece of data, for each redirect and each of up to 3 tries, with up to 30 seconds between
tries) are not cut by it, and a host that sends less than a MiB in the time left keeps the
download going until it has sent that MiB or the whole archive. So a slow host can take all of
R's minute, and the answer (503 `engine_busy`, or a 400 for the slow download) can come after
`deadline_seconds`, with no fixed bound on how long after. A client that goes away stops its
run, also while its archive is being unpacked, and so do the server stopping and a deadline that
leaves fewer than 60 seconds before R starts. A request cancelled while R runs (paper or
package) stops R and keeps its R slot until R has ended, so no other R run starts beside it.
`GET /engines` reports the limits; the error codes are in [API.md](API.md#the-r-engine).

The time limit (`METACHECK_R_TIMEOUT`, or `METACHECK_PACKAGE_R_TIMEOUT`) bounds R alone. On
top of it come: ending the run's processes before and after it (up to 10 seconds each, and 10
more for what R started); a first look at R, when the server does not know R's version yet (R's
version check: up to 60 seconds, and up to 30 more to end its processes); and, when a run names
another build of R metacheck than the server knows, asking R again (as long again). A request
can so take up to about 210 seconds longer than the time limit. A client's own time limit
should leave room for that. On `/package/check`, what happens before R starts (unpacking,
ending the run user's processes, the first look at R) counts against `deadline_seconds`; what
comes after R (ending its processes, asking R again) does not.

`GET /engines?refresh=1`, and the first look at R of a server whose default engine is Python,
start R too: they do it in an R slot, which they wait for at most 10 seconds (then
`engine_busy`) and keep until R has answered (also when the request is cancelled meanwhile),
so R never runs beside more R runs than the limit. When R does not answer its version check
within 60 seconds, R is unavailable (503 `engine_unavailable`) for 60 seconds, then asked
again (`GET /engines?refresh=1` asks at once): an R that hangs is not started by every request.

A server that is told to stop (SIGTERM or SIGINT, under `pytacheck serve` or uvicorn) stops
its R runs at once: R and everything it started are ended within a second or so, the request
is answered 503 `engine_stopped`, a request waiting for an R slot is answered the same, and
no R run starts after that. The server then answers its other requests (Python's checks run
to their end) and ends every process of its run users. So a process manager's stop timeout
(supervisord's `stopwaitsecs`, systemd's `TimeoutStopSec`) needs to cover Python's checks in
flight, not R's time limit. A server killed with SIGKILL cannot end its R runs: R then runs
until the wrapper's own kill timer (Isolation) ends it, and the next server, when it starts,
ends every process of its run users and removes the run folders left behind. Without run
users nothing but the server bounds R.

## Isolation

R metacheck runs the code of a paper's modules on a stranger's upload. pytacheck running as
root therefore never runs R as root: without a run user every caller (the REST API, the app,
`pytacheck r-engine`, `metacheck.rengine.run()`) refuses the R engine (the API answers 503
`engine_unavailable`, and `pytacheck serve --engine r` does not start; the app offers only
Python). With one:

* `METACHECK_R_RUN_USER`: the unprivileged users R runs as, separated by commas, one for
  each R run at a time (so at least `METACHECK_API_MAX_R_RUNS` of them). Each must be a user
  of its own, not root, not in root's group, not the system's shared `nobody` (uid 65534)
  nor in its group (gid 65534, the group of the helper below), and no two names of one uid: before and after every run, and when the server starts and
  stops, **every** process of the run user is ended. A run user belongs to one process at a
  time (below).
* `METACHECK_R_RUN_DIR`: a folder of root's that only root may write to and others may pass
  (mode 0711), inside folders that only root may change (a sticky folder such as `/tmp` is
  accepted on the way). Each run gets a folder in it, named after its run user's uid
  (`metacheck-r-<uid>-...`: the request, a copy of the paper in `paper/` under its own name or
  the unpacked package in `package/`, the runner and R's `TMPDIR`), that is recursively handed
  to the run user without following links, and removed after the run. It also holds each run
  user's lock (`run-user-<uid>.lock`). A server that starts removes the run folders a killed
  server left in it, for the run users it holds.
* `METACHECK_R_ENGINE_RSCRIPT`: a wrapper that drops to the run user and starts `Rscript`.
  pytacheck does not change its own user: it starts the wrapper with only `PATH`, the locale
  variables, `R_*` variables, `TMPDIR`, `METACHECK_R_RUN_USER` (the user of this run) and
  `METACHECK_R_RUN_ID` (the mark of this run's processes). The server's keys stay with the
  server.

Make each run user a system user created for this and used for nothing else: no login, no
password, no other service or person running as it. pytacheck refuses root, root's group, its
own user, `nobody` and a user in group 65534, but it cannot tell whether something else runs as
a run user, and it ends every process of the run user, whatever started it.

The run user is enforced as well as asked for: R refuses to run unless it runs as the run user
named in its request, with that user's group and no group of root's (`run.R` checks R's user
and group ids in `/proc/self/status` before it reads the paper: each user id must be the run
user's, each group id its primary group's, and no other group root's; its result names the user
R ran as, which must be the run user), and R's result must be a plain file of the run user's
(one link, not a symbolic link, not a pipe) of at most 16 MiB (a paper's result is a few
hundred kB, and pytacheck parses it as root), so a wrapper that did not drop to the run user and
its group fails every run. R's error output is never read from the run's folder: it is read from a pipe,
of which only the last 64 KiB are kept. `engine_build.isolated` is `true` for a server with run
users.

A run user's processes are ended all at once: pytacheck sends SIGKILL with `kill(-1)` as the
run user (`/bin/sh -c 'kill -s KILL -- -1; exit $((10 + $?))'`, started through `setpriv` as
root, so that it holds none of the server's open files once it is the run user; without
`setpriv`, Python drops to the run user in the child), which reaches every process of that
user in one step, so a process that forks and exits in a loop cannot slip between a look at
`/proc` and a kill. Only then does `/proc` show whether they have ended. The helper's exit
status says that `kill` ran (10, or 11 when there was nothing to signal); any other status,
such as that of a `setpriv` that refuses `--reuid`, `--regid` or `--clear-groups`, is a helper
that failed, and is logged. The helper runs with the run user's uid, which is what lets its
`kill(-1)` reach the run user's processes, but in a group of its own: gid 65534 (`nogroup`),
with no other group. Without privileges, Linux lets a process trace another (`ptrace`) or reach
into its memory (`/proc/<pid>/mem`) only when the other's user and group ids are all its own,
so no process of the run user can take the helper over and make it skip its `kill` yet exit
with 10 (which is why a run user in group 65534 is refused). A process of the run user can still
stop or kill the helper (one that stops every process of its user in a loop stops the helper
too), and that is a helper that failed: when the helper has not ended within 5 seconds, or
failed, pytacheck ends the run user's processes from root, pass after pass:
each pass stops every process of the run user it finds (and those a second look finds, started
meanwhile), then kills each of them. A stopped process cannot start another one until it is
resumed, and a killed one cannot be resumed, so processes that resume each other are gone after
one pass; one started meanwhile is found by the next pass. After a second of this the helper is
tried again, as a process that keeps changing its pid is ended only by the helper. A look at
`/proc` that finds no process of the run user does not show that it has none, as such a process
is missed by every look: the run user counts as having no process left only when a look finds
none right after a helper that got through. So a process that both keeps changing its pid and
stops the helper keeps its run user from being used for as long as it runs (each sweep fails
after 10 seconds), rather than being there when the next run starts. Ending a user's processes
one pid at a time remains a race that the run user's own processes take part in; a cgroup or a
PID namespace per run, which ends all of its processes at once, is the stronger bound, and a
wrapper can add one. A run starts only once its run user has no process left; a run user a
process of which could not be ended (one stuck in the kernel, or one that keeps changing its pid
and stops the helper) is taken last, and a run on it is answered 503 `engine_busy` until it has
none.

A run user belongs to one process at a time, by its lock: an `flock` on
`run-user-<uid>.lock` in `METACHECK_R_RUN_DIR`. A server takes the lock of each run user
when it starts and keeps it until it stops (the kernel lets go of it when the server ends,
however it ends, so the next server can take it), and it runs R as, ends the processes of and
removes the run folders of only the run users it holds. A run user another process holds is
skipped, with an error in the log that names that process, and taken once that process has let
go of it: the server tries again when a run needs a run user and on `GET /engines`, at most
every 5 seconds, and removes the run folders the other process left of it before its first run
as it. Meanwhile a server that holds none of its run users answers `engine=r` with 503
`engine_unavailable` (`GET /engines` says why) and runs Python's checks as before (a server
started with `--engine r` does not start then, as when R is missing). Outside a server (`pytacheck r-engine`, the app, `metacheck.rengine.run()`), each
run takes the lock of a free run user for its own length. So two servers, or a test run beside
a server, no longer end each other's runs: the later one does without the run users the earlier
one holds. Each lock file is root's and private (mode 0600): one that others could open (made by
hand, say) could be held through it by a process of the run user, so it is made private and
taken only at a later try. A server takes every free run user it is given, so under uvicorn's
`--workers` the first worker to start holds them all and the others answer `engine=r` with
503: run R in a server of one worker (as `pytacheck serve` starts). The lock is in the run folder, so it is seen
only by servers that use the same `METACHECK_R_RUN_DIR`: servers that name the same run user
must name the same run folder.

`ci/r-engine/Rscript-isolated` is such a wrapper, the one the tests use (abridged):

```sh
exec /usr/bin/env -i PATH=/usr/bin:/bin HOME=/var/lib/svr-r TMPDIR="$tmp" LANG=C.UTF-8 LC_ALL=C.UTF-8 \
  R_LIBS="$R_LIBS" R_LIBS_USER=/nonexistent R_LIBS_SITE=/nonexistent \
  R_ENVIRON_USER=/dev/null R_PROFILE_USER=/dev/null R_MAX_VSIZE=1536M \
  unshare --net -- setpriv --reuid="$user" --regid="$user" --clear-groups --no-new-privs \
    --inh-caps=-all --bounding-set=-all -- timeout -s KILL 600 \
    choom -n 1000 -- prlimit --as=4294967296 --nproc=256 -- /usr/bin/Rscript "$@"
```

It gives R no network (`unshare --net`: online modules need a wrapper that allows what they
reach), no groups or capabilities, a kill timer of its own (`timeout -s KILL`, as the run
user: the bound on R when the server was killed and could not end it; above
`METACHECK_R_TIMEOUT` and the version check's 60 seconds), a memory limit, at most 256
processes and threads of the run user (`--nproc`), and makes R the first process the kernel
ends when memory runs out. A deployment that needs online modules or other limits writes its
own; the contract is: run `Rscript` with the arguments given, as `METACHECK_R_RUN_USER` with its
primary group and no group of root's, and end it by itself some time after
`METACHECK_R_TIMEOUT` (and the extra time under Limits).

Points for whoever writes one:

* The wrapper starts as root, with the server's `PATH`: call its first program by its absolute
  path (`/usr/bin/env`), as above; after `env -i` the `PATH` is the wrapper's own.
* pytacheck ends a run user's processes between runs, but not its files outside the run's
  folder: its `HOME`, R's user folders in it (`tools::R_user_dir()`: cache, data and
  configuration) and `/dev/shm` carry over from one stranger's run to the next unless the
  wrapper gives each run its own (a mount namespace with an empty `HOME` and `/dev/shm`, or
  clearing them before each run).
* Bound the run user's processes and threads: `prlimit --nproc`, as above, or a cgroup's
  `pids.max`.

## Provenance

`engine_build` on each `/paper/check` answer and `GET /engines` name the bridge
(pytacheck's version and `METACHECK_BUILD_COMMIT`), R's version, R metacheck's version and
commit, and whether R runs isolated. They are what R said when asked with no paper
(`metacheck.rengine.info()`), never what a run wrote: code run on a stranger's file could
write anything there. A run that names another build is a 500 `engine_failed`, unless R,
asked again, names the run's build (R metacheck was changed under the server). The commit is the `RemoteSha` of R metacheck's
DESCRIPTION, which `pak` and `remotes` write when they install from GitHub; a package
installed from a folder has none unless it is added (as `ci/r-engine/Dockerfile` does).
`pytacheck r-engine` and `metacheck.rengine.info()` give the same.

## Testing against real R

The tests marked `r` run R metacheck itself: `/paper/check` with `engine=r` for the six
modules the Platform runs (`power`, `marginal`, `stat_check`, `stat_effect_size`,
`stat_p_exact`, `stat_p_nonsig`) compared with the answer recorded in
`tests/rengine/data/r_six_modules.json`, `/package/check` with `engine=r` on `demofile("repo")`,
multi-format data archives (`.xlsx`, `.xls`, `.sav`, `.dta`, `.ods`, `.rds`, `.RData`,
`.jasp`, `.zip`, `.7z`) and an unreadable `.xls` file, a 504 at a 2-second limit, no process
left behind (also a processx child in a session of its own, and when `pytacheck serve` is
stopped with SIGTERM: within seconds, not at the time limit), and the `engine_build` fields.
The tests marked `r_root` check the isolation as root, with a run user and a wrapper (for
both `/paper/check` and `/package/check`): R cannot read root's files, has no network and no
server key, a link left in place of the result is refused, a process of the run user that
changes its pid in a loop is ended with the run and never sees the next one, no process of
the run user can trace the helper that ends them (it runs in a group of its own), one that
stops every process of its user (the helper too) is ended and does not keep the next run from
starting, nor do processes that resume each other while one of them stops the helper, a
wrapper that does not drop to the run user (or keeps root's group) fails closed, a run does
not start while its run user has a process, a server ends what its run users left before it
serves, and a second server leaves the run user the first one holds alone (its processes and
run folders) and answers `engine=r` with 503 `engine_unavailable` until the first has
stopped, then takes the run user and runs R. Both skip where they cannot run; with
`METACHECK_REQUIRE_R=1` a skip fails (and `ci/r-engine/in-container.sh` fails on any skip
pytest reports, also a whole file's).

`ci/r-engine/` runs them in Docker, as the r-engine CI job does:

```sh
ci/r-engine/run-tests.sh          # builds the image if needed, then both runs below
```

The image (`ci/r-engine/Dockerfile`) is Debian 13 with Debian's own R (`r-base-core`,
4.5.0) and Pandoc (`pandoc`, 3.1.11.1, without Recommends and with no compiler), metacheck's
imports as binaries from Posit's dated snapshot of CRAN, and R metacheck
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
